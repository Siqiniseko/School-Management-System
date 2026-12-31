from flask import current_app
from flask_jwt_extended import jwt_required
from flask_restful import Resource, abort

import forms
from access import can_view_learner, learners_for
from api.common import api_user, body
from forms import FormError
from models import Fee, Learner


class MobilePaymentResource(Resource):
    @jwt_required()
    def get(self):
        user = api_user()
        if user.role not in ('learner', 'parent'):
            abort(403, error='Not allowed')
        ids = {i for (i,) in learners_for(user).with_entities(Learner.id)}
        fees = Fee.query.filter(Fee.learner_id.in_(ids)).order_by(Fee.due_date.desc()).all()
        return {'fees': [{
            'id': f.id, 'learner': f.learner.user.full_name, 'fee_type': f.fee_type, 'amount': f.amount,
            'paid': f.paid_amount, 'outstanding': f.outstanding, 'status': f.status, 'overdue': f.is_overdue,
            'due_date': f.due_date.isoformat() if f.due_date else None} for f in fees],
            'history': current_app.extensions['school']['payments'].get_payment_history(user.id)}

    @jwt_required()
    def post(self):
        """Report an EFT payment: fee_id, amount, reference"""
        user, data = api_user(), body()
        fee = forms.record(data, 'fee_id', Fee)
        if user.role not in ('learner', 'parent') or not can_view_learner(user, fee.learner_id):
            abort(404, error='Fee not found')
        payments = current_app.extensions['school']['payments']
        transaction, error = payments.submit_eft(fee, user.id, data.get('amount'),
                                                 forms.text(data, 'reference', max_length=100))
        if error:
            raise FormError(error)
        return payments.as_dict(transaction), 201
