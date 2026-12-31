"""Who may see and change what. Every route goes through these helpers."""
from functools import wraps

from flask import flash, jsonify, redirect, request, url_for
from flask_login import current_user
from sqlalchemy import or_

from models import (db, Class, ClassSubject, Learner, Notification, NotificationRead, Parent,
                    Subject, Teacher, TimetableEntry)
from timeutils import today


def wants_json():
    return request.path.startswith('/api/') or request.is_json or \
        request.headers.get('X-Requested-With') == 'fetch'


def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for('login'))
            if current_user.role not in roles:
                message = 'You do not have permission to access this page.'
                if wants_json():
                    return jsonify({'success': False, 'error': message}), 403
                flash(message, 'danger')
                return redirect(url_for('dashboard'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def profile_of(user):
    """The teacher/learner/parent row for a user, or None"""
    model = {'teacher': Teacher, 'learner': Learner, 'parent': Parent}.get(user.role)
    return model.query.filter_by(user_id=user.id).first() if model else None


def class_ids_for(user):
    """Ids of the classes a user belongs to (all of them for admin)"""
    if user.role == 'admin':
        return {i for (i,) in db.session.query(Class.id)}
    profile = profile_of(user)
    if not profile:
        return set()
    if user.role == 'teacher':
        ids = {i for (i,) in db.session.query(Class.id).filter_by(teacher_id=profile.id)}
        ids |= {i for (i,) in db.session.query(ClassSubject.class_id).filter_by(teacher_id=profile.id)}
        ids |= {i for (i,) in db.session.query(TimetableEntry.class_id).filter_by(teacher_id=profile.id)}
        return ids - {None}
    if user.role == 'learner':
        return {profile.class_id} - {None}
    return {c.class_id for c in profile.children} - {None}


def classes_for(user):
    ids = class_ids_for(user)
    return Class.query.filter(Class.id.in_(ids)).order_by(Class.grade, Class.name).all()


def subjects_for_class(user, class_id):
    """Subjects a user may assess in a class. Class teachers and admin get every class subject."""
    query = Subject.query.join(ClassSubject).filter(ClassSubject.class_id == class_id)
    cls = db.session.get(Class, class_id)
    teacher = profile_of(user) if user.role == 'teacher' else None
    if teacher and cls and cls.teacher_id != teacher.id:
        query = query.filter(ClassSubject.teacher_id == teacher.id)
    return query.order_by(Subject.name).all()


def learners_for(user):
    """Learners a user may see, as a query"""
    query = Learner.query
    if user.role in ('admin', 'accountant'):
        return query
    profile = profile_of(user)
    if not profile:
        return query.filter(db.false())
    if user.role == 'teacher':
        return query.filter(Learner.class_id.in_(class_ids_for(user)))
    if user.role == 'parent':
        return query.filter(Learner.parent_id == profile.id)
    return query.filter(Learner.id == profile.id)


def can_view_learner(user, learner_id):
    return learners_for(user).filter(Learner.id == learner_id).first() is not None


def notifications_for(user):
    """Active, unexpired notices addressed to this user, newest first"""
    target = or_(Notification.target_user_id == user.id,
                 db.and_(Notification.target_user_id.is_(None),
                         Notification.target_role.in_(['all', user.role])))
    if user.role == 'admin':  # admins see every broadcast they manage
        target = or_(Notification.target_user_id == user.id, Notification.target_user_id.is_(None))
    return Notification.query.filter(
        target,
        Notification.is_active.is_(True),
        or_(Notification.expiry_date.is_(None), Notification.expiry_date >= today())
    ).order_by(Notification.created_at.desc())


def unread_notifications_for(user):
    read = db.session.query(NotificationRead.notification_id).filter_by(user_id=user.id)
    return notifications_for(user).filter(Notification.id.notin_(read))
