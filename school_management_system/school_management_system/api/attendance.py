from flask import request
from flask_jwt_extended import jwt_required
from flask_restful import Resource

from access import learners_for
from api.common import api_user
from models import Attendance, Learner


class MobileAttendanceResource(Resource):
    @jwt_required()
    def get(self):
        """Newest first. ?learner_id= narrows it to one learner."""
        ids = {i for (i,) in learners_for(api_user()).with_entities(Learner.id)}
        wanted = request.args.get('learner_id', type=int)
        if wanted:
            ids &= {wanted}
        query = Attendance.query.filter(Attendance.learner_id.in_(ids))
        total, present = query.count(), query.filter(Attendance.status == 'present').count()
        return {'attendance_rate': round(present / total * 100, 1) if total else None, 'records': [{
            'id': a.id, 'learner_id': a.learner_id, 'learner': a.learner.user.full_name, 'date': a.date.isoformat(),
            'status': a.status, 'remarks': a.remarks} for a in query.order_by(Attendance.date.desc()).limit(200)]}
