from flask_jwt_extended import jwt_required
from flask_restful import Resource

from access import class_ids_for
from api.common import api_user, my_profile
from models import TimetableEntry


class MobileTimetableResource(Resource):
    @jwt_required()
    def get(self):
        user = api_user()
        if user.role == 'teacher':
            query = TimetableEntry.query.filter_by(teacher_id=my_profile(user).id)
        else:
            query = TimetableEntry.query.filter(TimetableEntry.class_id.in_(class_ids_for(user) if user.role != 'accountant' else []))
        return {'timetable': [{
            'id': e.id, 'day_of_week': e.day_of_week, 'period': e.period, 'start_time': f'{e.start_time:%H:%M}',
            'end_time': f'{e.end_time:%H:%M}', 'subject': e.subject.name, 'class': e.class_.name,
            'teacher': e.teacher.user.full_name, 'room': e.room
        } for e in query.order_by(TimetableEntry.day_of_week, TimetableEntry.start_time)]}
