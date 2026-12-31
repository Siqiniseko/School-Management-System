import json
import os
import secrets

from models import db, Fee, PaymentTransaction
from timeutils import local_now


class PaymentService:
    """Fee payments. A fee is only ever credited by complete_transaction()."""

    def __init__(self):
        self.stripe_api_key = os.environ.get('STRIPE_SECRET_KEY')
        self.stripe_webhook_secret = os.environ.get('STRIPE_WEBHOOK_SECRET')
        self.paypal_client_id = os.environ.get('PAYPAL_CLIENT_ID')
        self.paypal_client_secret = os.environ.get('PAYPAL_CLIENT_SECRET')
        self.paypal_mode = os.environ.get('PAYPAL_MODE', 'sandbox')

    def available_gateways(self):
        gateways = []
        if self.stripe_api_key and os.environ.get('STRIPE_PUBLISHABLE_KEY'):
            gateways.append('stripe')
        if self.paypal_client_id and self.paypal_client_secret:
            gateways.append('paypal')
        return gateways

    def _stripe(self):
        import stripe
        stripe.api_key = self.stripe_api_key
        return stripe

    def _paypal(self):
        import paypalrestsdk
        paypalrestsdk.configure({'mode': self.paypal_mode, 'client_id': self.paypal_client_id,
                                 'client_secret': self.paypal_client_secret})
        return paypalrestsdk

    @staticmethod
    def parse_amount(amount, fee):
        try:
            amount = round(float(amount), 2)
        except (TypeError, ValueError):
            return None, 'Enter a valid amount'
        if not 0 < amount < float('inf'):
            return None, 'The amount must be more than zero'
        if amount > fee.outstanding:
            return None, f'The amount is more than the R{fee.outstanding:,.2f} outstanding'
        return amount, None

    def _new_transaction(self, fee, user_id, amount, method, gateway, **extra):
        transaction = PaymentTransaction(
            transaction_id=f"TXN-{local_now():%Y%m%d%H%M%S}-{secrets.token_hex(3).upper()}",
            fee_id=fee.id, user_id=user_id, amount=amount, currency='ZAR', payment_method=method,
            payment_gateway=gateway, status='pending', **extra)
        db.session.add(transaction)
        db.session.flush()
        return transaction

    def complete_transaction(self, transaction, recorded_by=None, gateway_response=None):
        """Mark a payment as received and credit the fee. Safe to call twice (webhook + browser)."""
        updated = PaymentTransaction.query.filter_by(id=transaction.id, status='pending').update(
            {'status': 'completed', 'completed_at': local_now()}, synchronize_session=False)
        if not updated:
            db.session.rollback()
            return False
        db.session.refresh(transaction)
        if gateway_response:
            transaction.gateway_response = gateway_response
        fee = db.session.get(Fee, transaction.fee_id) if transaction.fee_id else None
        if fee:
            fee.paid_amount = round((fee.paid_amount or 0) + transaction.amount, 2)
            fee.status = 'paid' if fee.outstanding == 0 else 'partial'
            fee.payment_date = local_now().date()
            fee.payment_method = transaction.payment_method
            fee.transaction_id = transaction.transaction_id
            if recorded_by:
                fee.recorded_by = recorded_by
        db.session.commit()
        return True

    # Payments handled by the school office

    def submit_eft(self, fee, user_id, amount, reference, proof_file=None):
        """A parent or learner reports an EFT; the accountant confirms it later"""
        amount, error = self.parse_amount(amount, fee)
        if error:
            return None, error
        transaction = self._new_transaction(fee, user_id, amount, 'eft', 'manual',
                                            reference=reference, proof_file=proof_file)
        db.session.commit()
        return transaction, None

    def record_payment(self, fee, recorded_by, amount, method, reference=None):
        """The office receives a payment directly (cash, card machine, EFT)"""
        amount, error = self.parse_amount(amount, fee)
        if error:
            return None, error
        transaction = self._new_transaction(fee, recorded_by, amount, method, 'manual', reference=reference)
        self.complete_transaction(transaction, recorded_by)
        return transaction, None

    def review_eft(self, transaction, approve, reviewer_id):
        if transaction.status != 'pending' or transaction.payment_gateway != 'manual':
            return False, 'This payment has already been reviewed'
        if not approve:
            transaction.status = 'rejected'
            db.session.commit()
            return True, None
        if transaction.amount > transaction.fee.outstanding:
            return False, f'Only R{transaction.fee.outstanding:,.2f} is still outstanding on this fee'
        if not self.complete_transaction(transaction, reviewer_id):
            return False, 'This payment has already been reviewed'
        return True, None

    # Online gateways

    def process_fee_payment(self, fee_id, user_id, amount, payment_method='stripe', return_url=None, cancel_url=None):
        """Start an online payment"""
        fee = db.session.get(Fee, fee_id)
        if not fee:
            return None, 'Fee not found'
        amount, error = self.parse_amount(amount, fee)
        if error:
            return None, error
        if payment_method not in self.available_gateways():
            return None, f'{str(payment_method).title()} payments are not set up for this school'

        transaction = self._new_transaction(fee, user_id, amount, payment_method, payment_method)
        db.session.commit()
        metadata = {'transaction': str(transaction.id), 'fee_id': str(fee_id), 'user_id': str(user_id)}

        if payment_method == 'stripe':
            result, error = self.create_stripe_payment_intent(amount, metadata=metadata)
        else:
            result, error = self.create_paypal_payment(amount, description=f'School Fees - {fee.fee_type}',
                                                       return_url=return_url, cancel_url=cancel_url)
        if error:
            transaction.status = 'failed'
            transaction.gateway_response = str(error)
            db.session.commit()
            return None, str(error)
        transaction.transaction_id = result['id']
        db.session.commit()
        return result, None

    def create_stripe_payment_intent(self, amount, currency='zar', metadata=None):
        try:
            intent = self._stripe().PaymentIntent.create(
                amount=round(amount * 100), currency=currency, metadata=metadata or {},
                automatic_payment_methods={'enabled': True})
            return {'id': intent.id, 'client_secret': intent.client_secret, 'amount': amount}, None
        except Exception as e:
            return None, str(e)

    def confirm_stripe_payment(self, payment_intent_id):
        """Ask Stripe whether the payment succeeded, then credit the fee"""
        transaction = PaymentTransaction.query.filter_by(transaction_id=payment_intent_id).first()
        if not transaction:
            return False, 'Payment not found'
        try:
            intent = self._stripe().PaymentIntent.retrieve(payment_intent_id)
        except Exception as e:
            return False, str(e)
        if intent.status != 'succeeded':
            return False, f'Payment status: {intent.status}'
        self.complete_transaction(transaction, gateway_response=str(intent))
        return True, self.as_dict(transaction)

    def handle_stripe_webhook(self, payload, signature):
        if not self.stripe_webhook_secret:
            return False, 'Webhook secret not configured'
        try:
            event = self._stripe().Webhook.construct_event(payload, signature, self.stripe_webhook_secret)
        except Exception as e:
            return False, str(e)
        intent = event.data.object
        if event.type == 'payment_intent.succeeded':
            self.confirm_stripe_payment(intent.id)
        elif event.type == 'payment_intent.payment_failed':
            transaction = PaymentTransaction.query.filter_by(transaction_id=intent.id, status='pending').first()
            if transaction:
                # Stripe lets the payer retry the same intent, so it stays pending
                transaction.gateway_response = str(intent)
                db.session.commit()
        return True, event.type

    def create_paypal_payment(self, amount, currency=None, description='School Fees', return_url=None, cancel_url=None):
        # PayPal does not accept ZAR on every account type; it returns an error if so
        currency = currency or 'ZAR'
        try:
            payment = self._paypal().Payment({
                'intent': 'sale',
                'payer': {'payment_method': 'paypal'},
                'redirect_urls': {'return_url': return_url, 'cancel_url': cancel_url},
                'transactions': [{'amount': {'total': f'{amount:.2f}', 'currency': currency},
                                  'description': description}]})
            if not payment.create():
                return None, (payment.error or {}).get('message', 'PayPal rejected the payment')
        except Exception as e:
            return None, str(e)
        approval_url = next((link.href for link in payment.links if link.rel == 'approval_url'), None)
        return {'id': payment.id, 'approval_url': approval_url, 'amount': amount}, None

    def execute_paypal_payment(self, payment_id, payer_id):
        """Finish a PayPal payment after the payer approved it"""
        transaction = PaymentTransaction.query.filter_by(transaction_id=payment_id).first()
        if not transaction:
            return False, 'Payment not found'
        try:
            payment = self._paypal().Payment.find(payment_id)
            if not payment.execute({'payer_id': payer_id}):
                return False, (payment.error or {}).get('message', 'PayPal rejected the payment')
        except Exception as e:
            return False, str(e)
        self.complete_transaction(transaction, gateway_response=json.dumps(payment.to_dict(), default=str))
        return True, self.as_dict(transaction)

    @staticmethod
    def as_dict(t):
        return {
            'id': t.id,
            'transaction_id': t.transaction_id,
            'fee_type': t.fee.fee_type if t.fee else None,
            'learner': t.fee.learner.user.full_name if t.fee and t.fee.learner else None,
            'amount': t.amount,
            'currency': t.currency,
            'payment_method': t.payment_method,
            'reference': t.reference,
            'status': t.status,
            'created_at': t.created_at.isoformat(),
            'completed_at': t.completed_at.isoformat() if t.completed_at else None,
        }

    def get_payment_history(self, user_id):
        transactions = PaymentTransaction.query.filter_by(user_id=user_id).order_by(
            PaymentTransaction.created_at.desc()).all()
        return [self.as_dict(t) for t in transactions]
