from flask import current_app
from flask_jwt_extended import jwt_required
from flask_restful import Resource, abort

from api.common import api_user, my_profile
from models import VirtualClass


def as_dict(c):
    return {'id': c.id, 'title': c.title, 'class': c.class_.name if c.class_ else None,
            'subject': c.subject.name if c.subject else None, 'teacher': c.teacher.user.full_name if c.teacher else None,
            'start_time': c.start_time.isoformat(), 'end_time': c.end_time.isoformat(), 'duration': c.duration,
            'platform': c.platform, 'meeting_url': c.meeting_url, 'password': c.meeting_password}


class MobileVirtualClassResource(Resource):
    @jwt_required()
    def get(self, class_id=None):
        user, video = api_user(), current_app.extensions['school']['video']
        if class_id:
            return as_dict(video.visible_classes(user).filter(VirtualClass.id == class_id).first()
                           or abort(404, error='Virtual class not found'))
        return {'virtual_classes': [as_dict(c) for c in video.get_upcoming_classes(user)]}

    @jwt_required()
    def post(self, class_id=None):
        """Join a class: records a learner's attendance and returns the link"""
        user, video = api_user(), current_app.extensions['school']['video']
        lesson = video.visible_classes(user).filter(VirtualClass.id == (class_id or 0)).first() \
            or abort(404, error='Virtual class not found')
        if user.role == 'learner':
            video.track_attendance(lesson.id, my_profile(user).id)
        return as_dict(lesson)
