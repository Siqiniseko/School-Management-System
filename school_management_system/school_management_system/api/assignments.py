import json

from flask import current_app, request
from flask_jwt_extended import jwt_required
from flask_restful import Resource, abort

import forms
from access import class_ids_for
from api.common import api_user, my_profile
from forms import FormError
from models import db, Assignment, Notification, Submission
from timeutils import local_now


def as_dict(a, user):
    data = {'id': a.id, 'title': a.title, 'description': a.description, 'instructions': a.instructions,
            'subject': a.subject.name if a.subject else None, 'class': a.class_.name if a.class_ else None,
            'due_date': a.due_date.isoformat(), 'max_score': a.max_score, 'type': a.assignment_type,
            'allow_late_submission': a.allow_late_submission, 'is_published': a.is_published}
    if user.role == 'learner':
        s = a.submissions.filter_by(learner_id=user.learner_profile.id).first()
        data['submission'] = {'submitted_at': s.submitted_at.isoformat(), 'status': s.status, 'score': s.score,
                              'feedback': s.feedback, 'is_late': s.is_late} if s else None
    return data


class MobileAssignmentResource(Resource):
    @jwt_required()
    def get(self, assignment_id=None):
        user = api_user()
        query = Assignment.query.filter(Assignment.class_id.in_(class_ids_for(user)))
        if user.role == 'teacher':
            query = query.filter_by(teacher_id=my_profile(user).id)
        elif user.role != 'admin':
            query = query.filter(Assignment.is_published.is_(True))
        if assignment_id:
            row = query.filter(Assignment.id == assignment_id).first() or abort(404, error='Assignment not found')
            return as_dict(row, user)
        return {'assignments': [as_dict(a, user) for a in query.order_by(Assignment.due_date.desc())]}


class MobileSubmissionResource(Resource):
    @jwt_required()
    def post(self, assignment_id):
        """Multipart upload: one or more 'files', optional 'comments'"""
        user = api_user()
        if user.role != 'learner':
            abort(403, error='Only learners can submit assignments')
        learner = my_profile(user)
        assignment = Assignment.query.filter_by(id=assignment_id, class_id=learner.class_id, is_published=True).first() \
            or abort(404, error='Assignment not found')
        if Submission.query.filter_by(assignment_id=assignment.id, learner_id=learner.id).first():
            raise FormError('You have already submitted this assignment')
        is_late = local_now() > assignment.due_date
        if is_late and not assignment.allow_late_submission:
            raise FormError('Late submissions are not accepted')
        files = [f for f in request.files.getlist('files') if f and f.filename]
        if not files:
            raise FormError('Attach at least one file')
        submission = Submission(assignment_id=assignment.id, learner_id=learner.id, is_late=is_late,
                                comments=forms.text(request.form, 'comments', required=False))
        db.session.add(submission)
        db.session.flush()
        saved = []
        for file in files:
            info, error = current_app.extensions['school']['files'].save_submission_file(file, submission.id)
            if error:
                raise FormError(f'{file.filename}: {error}')
            saved.append(info['filename'])
        submission.files = json.dumps(saved)
        db.session.add(Notification(title=f'New Submission: {assignment.title}'[:200], type='assignment',
                                    message=f'{user.full_name} has submitted {assignment.title}.',
                                    target_user_id=assignment.teacher.user_id, created_by=user.id))
        db.session.commit()
        return {'success': True, 'submission_id': submission.id, 'is_late': is_late}, 201
