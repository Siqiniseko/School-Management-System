from flask import request
from flask_jwt_extended import jwt_required
from flask_restful import Resource, abort

from access import learners_for
from api.common import api_user
from models import Grade, Learner


def as_dict(g):
    return {'id': g.id, 'learner_id': g.learner_id, 'learner': g.learner.user.full_name,
            'subject': g.subject.name if g.subject else None, 'assessment_type': g.assessment_type, 'score': g.score,
            'max_score': g.max_score, 'percentage': g.percentage, 'grade_letter': g.grade_letter, 'term': g.term,
            'academic_year': g.academic_year, 'date': g.date.isoformat() if g.date else None, 'remarks': g.remarks}


class MobileGradeResource(Resource):
    @jwt_required()
    def get(self, grade_id=None):
        user = api_user()
        if user.role == 'accountant':
            abort(403, error='Not allowed')
        ids = {i for (i,) in learners_for(user).with_entities(Learner.id)}
        query = Grade.query.filter(Grade.learner_id.in_(ids))
        if grade_id:
            return as_dict(query.filter(Grade.id == grade_id).first() or abort(404, error='Mark not found'))
        if request.args.get('learner_id'):
            query = query.filter(Grade.learner_id == request.args.get('learner_id', type=int))
        return {'grades': [as_dict(g) for g in query.order_by(Grade.date.desc(), Grade.id.desc()).limit(200)]}
