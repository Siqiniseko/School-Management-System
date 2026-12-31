from flask_jwt_extended import jwt_required
from flask_restful import Resource, abort
from sqlalchemy import or_

import forms
from api.common import api_user, body
from forms import FormError
from models import db, Message, User
from timeutils import local_now


def as_dict(m):
    return {'id': m.id, 'from': m.sender.full_name, 'from_id': m.sender_id, 'to': m.receiver.full_name,
            'to_id': m.receiver_id, 'subject': m.subject, 'content': m.content, 'sent_at': m.sent_at.isoformat(),
            'is_read': m.is_read}


class MobileMessageResource(Resource):
    @jwt_required()
    def get(self, message_id=None):
        user = api_user()
        query = Message.query.filter(or_(Message.sender_id == user.id, Message.receiver_id == user.id))
        if message_id:
            message = query.filter(Message.id == message_id).first() or abort(404, error='Message not found')
            if message.receiver_id == user.id and not message.is_read:
                message.is_read, message.read_at = True, local_now()
                db.session.commit()
            return as_dict(message)
        return {'messages': [as_dict(m) for m in query.order_by(Message.sent_at.desc()).limit(100)]}

    @jwt_required()
    def post(self, message_id=None):
        user, data = api_user(), body()
        receiver = forms.record(data, 'receiver_id', User, 'Recipient')
        has_written = Message.query.filter_by(sender_id=receiver.id, receiver_id=user.id).first()
        if not receiver.is_active or receiver.id == user.id or (
                user.role in ('learner', 'parent') and not has_written
                and receiver.role not in ('admin', 'teacher', 'accountant')):
            raise FormError('You cannot send a message to that person')
        message = Message(sender_id=user.id, receiver_id=receiver.id, subject=forms.text(data, 'subject', max_length=200),
                          content=forms.text(data, 'content'), parent_message_id=message_id)
        db.session.add(message)
        db.session.commit()
        return as_dict(message), 201
