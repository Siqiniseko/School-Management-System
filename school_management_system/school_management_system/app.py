import csv
import io
import json
import os
from urllib.parse import urlparse

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, \
    send_from_directory, url_for
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from flask_wtf.csrf import CSRFError, CSRFProtect
from sqlalchemy import func, or_

import forms
from access import (can_view_learner, class_ids_for, classes_for, learners_for, notifications_for, profile_of,
                    role_required, subjects_for_class, unread_notifications_for, wants_json)
from analytics_service import AnalyticsService
from api import mobile_api
from config import Config
from database import grade_letter, init_db
from email_service import (init_mail, send_assignment_notification, send_grade_notification,
                           send_message_notification, send_notification_email)
from file_handler import FileHandler
from forms import FormError
from management import manage
from models import (db, User, Teacher, Learner, Class, Subject, Attendance, Fee, Notification,
                    NotificationRead, Grade, TimetableEntry, Assignment, Submission, Message, ParentTeacherMessage,
                    PaymentTransaction, Report, VirtualClass)
from payment_service import PaymentService
from plagiarism_detector import PlagiarismDetector
from predictive_analytics import PredictiveAnalytics
from report_service import ReportGenerator
from sms_service import SMSService
from timeutils import current_term, current_year, local_now, today
from video_conferencing import VideoConferenceService

app = Flask(__name__)
app.config.from_object(Config)

db.init_app(app)
init_mail(app)
JWTManager(app)
csrf = CSRFProtect(app)
CORS(app, resources={r'/api/mobile/*': {'origins': os.environ.get('MOBILE_CORS_ORIGINS', '*').split(',')}})

login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Please log in to access this page.'
login_manager.login_message_category = 'info'

# Initialize services
report_generator = ReportGenerator(app.config['REPORT_FOLDER'])
analytics_service = AnalyticsService()
file_handler = FileHandler(app.config['UPLOAD_FOLDER'])
sms_service = SMSService()
payment_service = PaymentService()
video_service = VideoConferenceService()
plagiarism_detector = PlagiarismDetector(app.config['UPLOAD_FOLDER'])
predictive_analytics = PredictiveAnalytics()
app.extensions['school'] = {'files': file_handler, 'payments': payment_service, 'video': video_service}

app.register_blueprint(manage, url_prefix='/manage')
csrf.exempt(mobile_api)  # the mobile API uses JWT, not cookies
app.register_blueprint(mobile_api, url_prefix='/api/mobile')

DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']
ASSESSMENT_TYPES = ['homework', 'project', 'test', 'exam']
TERMS = ['Term 1', 'Term 2', 'Term 3', 'Term 4']


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


@app.template_filter('from_json')
def from_json(value):
    return json.loads(value) if value else []


@app.template_filter('money')
def money(value):
    return f'R {value or 0:,.2f}'


@app.context_processor
def template_globals():
    values = {'now': local_now(), 'today': today(), 'current_year': current_year(), 'current_term': current_term(),
              'terms': TERMS, 'days': DAYS, 'assessment_types': ASSESSMENT_TYPES, 'demo_mode': app.config['DEMO_MODE'],
              'unread_messages': 0}
    if current_user.is_authenticated:
        values['unread_messages'] = Message.query.filter_by(receiver_id=current_user.id, is_read=False).count()
    return values


@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    return response


# Errors

def go_back():
    """The page the request came from, if it is one of ours"""
    referrer = request.referrer
    if referrer and urlparse(referrer).netloc == request.host and urlparse(referrer).path != request.path:
        return redirect(referrer)
    return redirect(url_for('dashboard') if current_user.is_authenticated else url_for('login'))


@app.errorhandler(FormError)
def form_error(error):
    db.session.rollback()
    if wants_json():
        return jsonify({'success': False, 'error': str(error)}), 400
    flash(str(error), 'danger')
    if request.referrer and urlparse(request.referrer).netloc == request.host:
        return redirect(request.referrer)
    return go_back()


@app.errorhandler(CSRFError)
def csrf_error(error):
    message = 'Your session expired. Please try again.'
    if wants_json():
        return jsonify({'success': False, 'error': message}), 400
    flash(message, 'warning')
    return redirect(url_for('login'))


@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
@app.errorhandler(500)
def http_error(error):
    messages = {403: 'You do not have permission to see this.', 404: 'We could not find that page.',
                413: 'That upload is too large.', 500: 'Something went wrong on our side. Please try again.'}
    if error.code == 500:
        db.session.rollback()
    if wants_json():
        return jsonify({'success': False, 'error': messages[error.code]}), error.code
    return render_template('error.html', code=error.code, message=messages[error.code]), error.code


# Sign in

def safe_next(target):
    """Only follow ?next= to a page on this site"""
    return bool(target) and target.startswith('/') and not target.startswith(('//', '/\\')) \
        and '\\' not in target and not any(ord(c) < 32 for c in target)


@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    return render_template('index.html')


DEMO_USERS = {'admin': 'admin', 'teacher': 'zanele.dlamini', 'learner': 'thabo.ndlovu', 'parent': 'parent.ndlovu',
              'accountant': 'finance.officer'}


@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        role = request.form.get('role')
        if role and app.config['DEMO_MODE'] and role in DEMO_USERS:
            user = User.query.filter_by(username=DEMO_USERS[role]).first()
            valid = user is not None
        else:
            user = User.query.filter_by(username=(request.form.get('username') or '').strip()).first()
            valid = user is not None and user.check_password(request.form.get('password') or '')

        if valid and user.is_active:
            user.last_login = local_now()
            db.session.commit()
            login_user(user, remember=True)
            flash(f'Welcome back, {user.full_name}!', 'success')
            next_page = request.args.get('next')
            return redirect(next_page if safe_next(next_page) else url_for('dashboard'))
        flash('Invalid username or password', 'danger')

    return render_template('login.html')


@app.route('/logout')
@login_required
def logout():
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('login'))


# Dashboards

def missing_profile():
    return render_template('error.html', code='Profile missing',
                           message='Your account is not linked to a school record yet. Please contact the school office.')


@app.route('/dashboard')
@login_required
def dashboard():
    """Route to appropriate dashboard based on user role"""
    if current_user.role in DEMO_USERS:
        return redirect(url_for(f'{current_user.role}_dashboard'))
    logout_user()
    flash('Invalid user role', 'danger')
    return redirect(url_for('login'))


def attendance_counts(*filters):
    """Total, present, absent and late, plus a percentage"""
    rows = dict(db.session.query(Attendance.status, func.count(Attendance.id)).filter(*filters).group_by(
        Attendance.status).all())
    total = sum(rows.values())
    return {'total': total, 'present': rows.get('present', 0), 'absent': rows.get('absent', 0),
            'late': rows.get('late', 0), 'excused': rows.get('excused', 0),
            'percentage': round(rows.get('present', 0) / total * 100) if total else 0}


def fee_totals(fees):
    total, paid = sum(f.amount for f in fees), sum(f.paid_amount or 0 for f in fees)
    return {'total_fees': total, 'paid_fees': paid, 'outstanding_fees': sum(f.outstanding for f in fees)}


def school_fee_stats():
    total, collected = db.session.query(func.sum(Fee.amount), func.sum(Fee.paid_amount)).one()
    return total or 0, collected or 0


@app.route('/admin/dashboard')
@login_required
@role_required('admin')
def admin_dashboard():
    grade_stats = dict(db.session.query(Learner.grade, func.count(Learner.id)).group_by(
        Learner.grade).order_by(Learner.grade).all())
    total_fees, collected_fees = school_fee_stats()
    return render_template('admin_dashboard.html',
                           total_learners=Learner.query.count(),
                           total_teachers=Teacher.query.count(),
                           total_classes=Class.query.count(),
                           total_subjects=Subject.query.count(),
                           grade_stats=grade_stats,
                           attendance=attendance_counts(Attendance.date == today()),
                           collected_fees=collected_fees,
                           outstanding_fees=total_fees - collected_fees,
                           recommendations=analytics_service.get_recommendations(current_user),
                           recent_notifications=notifications_for(current_user).limit(5).all())


@app.route('/teacher/dashboard')
@login_required
@role_required('teacher')
def teacher_dashboard():
    teacher = profile_of(current_user)
    if not teacher:
        return missing_profile()
    teacher_classes = classes_for(current_user)
    lessons = TimetableEntry.query.filter_by(teacher_id=teacher.id, day_of_week=today().weekday()).order_by(
        TimetableEntry.start_time).all()
    ungraded = Submission.query.join(Assignment).filter(
        Assignment.teacher_id == teacher.id, Submission.score.is_(None)).count()
    marked = {i for (i,) in db.session.query(Attendance.class_id).filter(Attendance.date == today()).distinct()}
    return render_template('teacher_dashboard.html',
                           teacher=teacher,
                           teacher_classes=teacher_classes,
                           total_learners=learners_for(current_user).count(),
                           lessons=lessons, ungraded=ungraded, marked=marked,
                           recommendations=analytics_service.get_recommendations(current_user),
                           notifications=notifications_for(current_user).limit(5).all())


@app.route('/learner/dashboard')
@login_required
@role_required('learner')
def learner_dashboard():
    learner = profile_of(current_user)
    if not learner:
        return missing_profile()
    due = Assignment.query.filter(
        Assignment.class_id == learner.class_id, Assignment.is_published.is_(True),
        Assignment.due_date >= local_now(),
        ~Assignment.submissions.any(Submission.learner_id == learner.id)).order_by(Assignment.due_date).limit(5).all()
    lessons = TimetableEntry.query.filter_by(class_id=learner.class_id, day_of_week=today().weekday()).order_by(
        TimetableEntry.start_time).all() if learner.class_id else []
    return render_template('learner_dashboard.html',
                           learner=learner,
                           recent_grades=learner.grades.order_by(Grade.date.desc(), Grade.id.desc()).limit(5).all(),
                           attendance=attendance_counts(Attendance.learner_id == learner.id),
                           due=due, lessons=lessons,
                           recommendations=analytics_service.get_recommendations(current_user),
                           notifications=notifications_for(current_user).limit(5).all(),
                           **fee_totals(learner.fee_records.all()))


@app.route('/parent/dashboard')
@login_required
@role_required('parent')
def parent_dashboard():
    parent = profile_of(current_user)
    if not parent:
        return missing_profile()
    children = [{
        'learner': child,
        'recent_grades': child.grades.order_by(Grade.date.desc(), Grade.id.desc()).limit(3).all(),
        'attendance': attendance_counts(Attendance.learner_id == child.id),
        **fee_totals(child.fee_records.all())
    } for child in parent.children]
    return render_template('parent_dashboard.html', parent=parent, children_data=children,
                           notifications=notifications_for(current_user).limit(5).all())


@app.route('/accountant/dashboard')
@login_required
@role_required('accountant')
def accountant_dashboard():
    total_fees, collected_fees = school_fee_stats()
    grade_collection = db.session.query(
        Learner.grade, func.sum(Fee.amount).label('total'), func.sum(Fee.paid_amount).label('collected')
    ).join(Fee, Fee.learner_id == Learner.id).group_by(Learner.grade).order_by(Learner.grade).all()
    return render_template('accountant_dashboard.html',
                           total_fees=total_fees,
                           collected_fees=collected_fees,
                           outstanding_fees=total_fees - collected_fees,
                           recent_transactions=PaymentTransaction.query.filter_by(status='completed').order_by(
                               PaymentTransaction.completed_at.desc()).limit(10).all(),
                           grade_collection=grade_collection,
                           pending=PaymentTransaction.query.filter_by(status='pending', payment_gateway='manual').count(),
                           overdue_fees=Fee.query.filter(Fee.due_date < today(), Fee.status != 'paid').order_by(
                               Fee.due_date).all(),
                           notifications=notifications_for(current_user).limit(5).all())


@app.route('/api/attendance/today')
@login_required
@role_required('admin', 'teacher')
def api_today_attendance():
    return jsonify(attendance_counts(Attendance.date == today(), Attendance.class_id.in_(class_ids_for(current_user))))


@app.route('/api/fees/summary')
@login_required
@role_required('admin', 'accountant')
def api_fees_summary():
    total, collected = school_fee_stats()
    return jsonify({'total': total, 'collected': collected, 'outstanding': total - collected,
                    'overdue_count': Fee.query.filter(Fee.due_date < today(), Fee.status != 'paid').count()})


# Notifications

@app.route('/api/notifications/recent')
@login_required
def api_recent_notifications():
    """Unread notifications for the bell"""
    unread = unread_notifications_for(current_user)
    return jsonify({'count': unread.count(), 'items': [{
        'id': n.id, 'title': n.title, 'message': n.message, 'type': n.type,
        'created_at': n.created_at.strftime('%Y-%m-%d %H:%M')
    } for n in unread.limit(5)]})


def mark_read(notifications):
    done = {i for (i,) in db.session.query(NotificationRead.notification_id).filter_by(user_id=current_user.id)}
    for n in notifications:
        if n.id not in done:
            db.session.add(NotificationRead(notification_id=n.id, user_id=current_user.id))
    db.session.commit()


@app.route('/api/notifications/<int:notification_id>/read', methods=['POST'])
@login_required
def mark_notification_read(notification_id):
    notification = notifications_for(current_user).filter(Notification.id == notification_id).first_or_404()
    mark_read([notification])
    return jsonify({'success': True})


@app.route('/notifications')
@login_required
def view_notifications():
    notifications = notifications_for(current_user).limit(100).all()
    unread = {n.id for n in unread_notifications_for(current_user)}
    mark_read(notifications)
    return render_template('notifications.html', notifications=notifications, unread=unread)


def notify_user(user, title, message, kind):
    """Add an in-app notification and email it if email is set up"""
    notification = Notification(title=title[:200], message=message, type=kind, target_user_id=user.id,
                                created_by=current_user.id)
    db.session.add(notification)
    db.session.commit()
    send_notification_email(user, notification)


# Timetable

@app.route('/timetable')
@login_required
def view_timetable():
    """Weekly timetable. Teachers see their own lessons, or any of their classes."""
    classes = classes_for(current_user)
    allowed = {c.id for c in classes}
    class_id = request.args.get('class_id', type=int)
    teacher = profile_of(current_user) if current_user.role == 'teacher' else None
    if class_id not in allowed:
        class_id = None if teacher or not classes else classes[0].id
    query = TimetableEntry.query
    if class_id:
        entries = query.filter_by(class_id=class_id).all()
    elif teacher:
        entries = query.filter_by(teacher_id=teacher.id).all()
    else:
        entries = []
    grid = {}
    for e in entries:
        grid.setdefault(e.period, {}).setdefault(e.day_of_week, []).append(e)
    return render_template('timetable.html', classes=classes, class_id=class_id, grid=dict(sorted(grid.items())),
                           own=bool(teacher and not class_id),
                           subjects=Subject.query.order_by(Subject.name).all(),
                           teachers=Teacher.query.all())


def read_entry(entry, data):
    """Fill a timetable entry from submitted data, refusing double bookings"""
    entry.class_id = forms.record(data, 'class_id', Class).id
    entry.subject_id = forms.record(data, 'subject_id', Subject).id
    entry.teacher_id = forms.record(data, 'teacher_id', Teacher).id
    entry.day_of_week = forms.number(data, 'day_of_week', 'Day', low=0, high=4, integer=True)
    entry.period = forms.number(data, 'period', low=1, high=10, integer=True)
    entry.start_time = forms.moment(data, 'start_time', '%H:%M').time()
    entry.end_time = forms.moment(data, 'end_time', '%H:%M').time()
    entry.room = forms.text(data, 'room', required=False, max_length=20)
    entry.term = forms.choice(data, 'term', TERMS, default=current_term())
    entry.academic_year = entry.academic_year or current_year()
    if entry.end_time <= entry.start_time:
        raise FormError('The lesson must end after it starts')

    with db.session.no_autoflush:
        for other in TimetableEntry.query.filter(
                TimetableEntry.day_of_week == entry.day_of_week, TimetableEntry.id != (entry.id or 0),
                or_(TimetableEntry.class_id == entry.class_id, TimetableEntry.teacher_id == entry.teacher_id,
                    db.and_(TimetableEntry.room == entry.room, TimetableEntry.room.isnot(None)))):
            if other.start_time < entry.end_time and entry.start_time < other.end_time:
                what = 'This class' if other.class_id == entry.class_id else \
                    'This teacher' if other.teacher_id == entry.teacher_id else 'This room'
                raise FormError(f'{what} already has {other.subject.name} ({other.class_.name}) from '
                                f'{other.start_time:%H:%M} to {other.end_time:%H:%M}')


@app.route('/api/timetable', methods=['GET', 'POST', 'PUT', 'DELETE'])
@login_required
@role_required('admin', 'teacher')
def manage_timetable():
    """API endpoint for timetable management. Teachers can read; only admin can change it."""
    if request.method == 'GET':
        query = TimetableEntry.query
        for key in ('class_id', 'teacher_id'):
            if request.args.get(key):
                query = query.filter_by(**{key: request.args.get(key, type=int)})
        return jsonify([{
            'id': e.id, 'class_id': e.class_id, 'subject_id': e.subject_id, 'teacher_id': e.teacher_id,
            'day_of_week': e.day_of_week, 'period': e.period, 'start_time': f'{e.start_time:%H:%M}',
            'end_time': f'{e.end_time:%H:%M}', 'room': e.room
        } for e in query.order_by(TimetableEntry.day_of_week, TimetableEntry.period)])

    if current_user.role != 'admin':
        return jsonify({'success': False, 'error': 'Only an administrator can change the timetable'}), 403

    if request.method == 'DELETE':
        entry = db.session.get(TimetableEntry, request.args.get('id', type=int) or 0) or abort(404)
        db.session.delete(entry)
    else:
        data = request.get_json(silent=True) or {}
        if request.method == 'POST':
            entry = TimetableEntry()
        else:
            entry = forms.record(data, 'id', TimetableEntry, 'Lesson')
        read_entry(entry, data)
        db.session.add(entry)
    db.session.commit()
    return jsonify({'success': True, 'id': entry.id})


# Assignments

def own_assignment(assignment_id):
    """An assignment the current teacher owns, or 404"""
    teacher = profile_of(current_user)
    return Assignment.query.filter_by(id=assignment_id, teacher_id=teacher.id if teacher else 0).first_or_404()


@app.route('/assignments')
@login_required
def view_assignments():
    """View assignments based on user role"""
    classes = classes_for(current_user)
    if current_user.role == 'learner':
        learner = profile_of(current_user)
        if not learner:
            return missing_profile()
        assignments = Assignment.query.filter_by(class_id=learner.class_id, is_published=True).order_by(
            Assignment.due_date.desc()).all() if learner.class_id else []
        submissions = {s.assignment_id: s for s in learner.submissions}
        graded = sum(1 for a in assignments if a.id in submissions and submissions[a.id].score is not None)
        submitted = sum(1 for a in assignments if a.id in submissions) - graded
        return render_template('assignments_learner.html', assignments=assignments, submissions=submissions,
                               stats=[submitted, len(assignments) - submitted - graded, graded])

    query = Assignment.query
    if current_user.role == 'teacher':
        teacher = profile_of(current_user)
        if not teacher:
            return missing_profile()
        query = query.filter_by(teacher_id=teacher.id)
    elif current_user.role == 'parent':
        query = query.filter(Assignment.class_id.in_(class_ids_for(current_user)), Assignment.is_published.is_(True))
    elif current_user.role == 'accountant':
        abort(403)
    children = profile_of(current_user).children.all() if current_user.role == 'parent' and profile_of(current_user) else []
    return render_template('assignments.html', assignments=query.order_by(Assignment.due_date.desc()).all(),
                           classes=classes, children=children,
                           class_subjects={c.id: [{'id': s.id, 'name': s.name} for s in
                                                  subjects_for_class(current_user, c.id)] for c in classes}
                           if current_user.role == 'teacher' else {})


def check_class_and_subject(data):
    """The class and subject submitted, if the current user teaches them"""
    cls = forms.record(data, 'class_id', Class)
    subject = forms.record(data, 'subject_id', Subject)
    if cls.id not in class_ids_for(current_user) or subject not in subjects_for_class(current_user, cls.id):
        raise FormError('You do not teach that subject to that class')
    return cls, subject


@app.route('/assignments/create', methods=['POST'])
@login_required
@role_required('teacher')
def create_assignment():
    """Create new assignment"""
    teacher = profile_of(current_user) or abort(403)
    data = request.form
    cls, subject = check_class_and_subject(data)
    assignment = Assignment(
        title=forms.text(data, 'title', max_length=200),
        description=forms.text(data, 'description'),
        class_id=cls.id, subject_id=subject.id, teacher_id=teacher.id,
        due_date=forms.date_time(data, 'due_date'),
        max_score=forms.number(data, 'max_score', 'Maximum mark', low=1, high=1000, default=100),
        weight=forms.number(data, 'weight', low=0.1, high=100, default=1.0),
        assignment_type=forms.choice(data, 'assignment_type', ASSESSMENT_TYPES, default='homework'),
        allow_late_submission=data.get('allow_late') == 'on',
        late_penalty=forms.number(data, 'late_penalty', low=0, high=100, default=0),
        instructions=forms.text(data, 'instructions', required=False),
        is_published=data.get('publish') == 'on'
    )
    db.session.add(assignment)
    db.session.flush()

    attachments = []
    for file in request.files.getlist('attachments'):
        if file and file.filename:
            file_info, error = file_handler.save_assignment_file(file, assignment.id)
            if error:
                raise FormError(f'{file.filename}: {error}')
            attachments.append(file_info['filename'])
    assignment.attachments = json.dumps(attachments)
    db.session.commit()

    if assignment.is_published:
        send_assignment_notification(cls.learners.all(), assignment)
    flash('Assignment created successfully!', 'success')
    return redirect(url_for('view_assignments'))


@app.route('/assignments/<int:assignment_id>/publish', methods=['POST'])
@login_required
@role_required('teacher')
def publish_assignment(assignment_id):
    assignment = own_assignment(assignment_id)
    assignment.is_published = not assignment.is_published
    db.session.commit()
    if assignment.is_published:
        send_assignment_notification(assignment.class_.learners.all(), assignment)
    flash('Assignment published.' if assignment.is_published else 'Assignment hidden from learners.', 'success')
    return redirect(url_for('view_assignments'))


@app.route('/assignments/<int:assignment_id>/submissions')
@login_required
@role_required('teacher', 'admin')
def assignment_submissions(assignment_id):
    assignment = db.get_or_404(Assignment, assignment_id) if current_user.role == 'admin' else own_assignment(assignment_id)
    submissions = {s.learner_id: s for s in assignment.submissions}
    learners = assignment.class_.learners.join(User).order_by(User.full_name).all()
    return render_template('submissions.html', assignment=assignment, learners=learners, submissions=submissions)


@app.route('/assignments/<int:assignment_id>/submit', methods=['POST'])
@login_required
@role_required('learner')
def submit_assignment(assignment_id):
    """Submit assignment"""
    learner = profile_of(current_user) or abort(403)
    assignment = Assignment.query.filter_by(id=assignment_id, class_id=learner.class_id,
                                            is_published=True).first_or_404()
    if Submission.query.filter_by(assignment_id=assignment.id, learner_id=learner.id).first():
        raise FormError('You have already submitted this assignment.')
    is_late = local_now() > assignment.due_date
    if is_late and not assignment.allow_late_submission:
        raise FormError('The due date has passed and late submissions are not accepted.')
    files = [f for f in request.files.getlist('files') if f and f.filename]
    if not files:
        raise FormError('Choose at least one file to submit.')

    submission = Submission(assignment_id=assignment.id, learner_id=learner.id,
                            comments=forms.text(request.form, 'comments', required=False), is_late=is_late)
    db.session.add(submission)
    db.session.flush()
    uploaded = []
    for file in files:
        file_info, error = file_handler.save_submission_file(file, submission.id)
        if error:
            raise FormError(f'{file.filename}: {error}')
        uploaded.append(file_info['filename'])
    submission.files = json.dumps(uploaded)
    db.session.commit()

    notify_user(assignment.teacher.user, f'New Submission: {assignment.title}',
                f'{current_user.full_name} has submitted {assignment.title}.', 'assignment')
    flash('Assignment submitted successfully!', 'success')
    return redirect(url_for('view_assignments'))


@app.route('/assignments/<int:assignment_id>/grade', methods=['POST'])
@login_required
@role_required('teacher')
def grade_submission(assignment_id):
    """Grade a submission, or change an earlier grade"""
    assignment = own_assignment(assignment_id)
    data = request.get_json(silent=True) or request.form
    submission = Submission.query.filter_by(
        assignment_id=assignment.id,
        learner_id=forms.number(data, 'learner_id', 'Learner', integer=True)).first_or_404()
    score = forms.number(data, 'score', 'Mark', low=0, high=assignment.max_score)
    if submission.is_late and assignment.late_penalty:
        score = round(score * (1 - assignment.late_penalty / 100), 2)

    submission.score = score
    submission.feedback = forms.text(data, 'feedback', required=False)
    submission.graded_by = current_user.id
    submission.graded_at = local_now()
    submission.status = 'graded'

    grade = submission.grade_record or Grade(submission_id=submission.id, learner_id=submission.learner_id)
    grade.subject_id = assignment.subject_id
    grade.assessment_type = assignment.assignment_type
    grade.score, grade.max_score, grade.weight = score, assignment.max_score, assignment.weight
    grade.term, grade.academic_year = current_term(assignment.due_date), str(assignment.due_date.year)
    grade.date, grade.recorded_by, grade.remarks = today(), current_user.id, submission.feedback
    grade.grade_letter = grade_letter(score / assignment.max_score * 100)
    db.session.add(grade)
    db.session.commit()

    send_grade_notification(submission.learner, grade)
    notify_user(submission.learner.user, f'Marked: {assignment.title}',
                f'You got {score:g}/{assignment.max_score:g} for {assignment.title}.', 'grade')
    if wants_json():
        return jsonify({'success': True, 'score': score})
    flash(f'Mark saved: {score:g}/{assignment.max_score:g}' +
          (f' after the {assignment.late_penalty:g}% late penalty' if submission.is_late and assignment.late_penalty else ''),
          'success')
    return redirect(url_for('assignment_submissions', assignment_id=assignment.id))


# Messages and parent-teacher meetings

def contacts():
    """People the current user may write to. Learners and parents can only reach staff."""
    query = User.query.filter(User.id != current_user.id, User.is_active.is_(True))
    if current_user.role in ('learner', 'parent'):
        query = query.filter(User.role.in_(['admin', 'teacher', 'accountant']))
    return query.order_by(User.role, User.full_name)


@app.route('/messages')
@login_required
def view_messages():
    """View messages inbox"""
    received = current_user.received_messages.order_by(Message.sent_at.desc()).all()
    sent = current_user.sent_messages.order_by(Message.sent_at.desc()).all()
    profile = profile_of(current_user)
    meetings, children, teachers = [], [], []
    if current_user.role in ('parent', 'teacher') and profile:
        column = ParentTeacherMessage.parent_id if current_user.role == 'parent' else ParentTeacherMessage.teacher_id
        meetings = ParentTeacherMessage.query.filter(column == profile.id).order_by(
            ParentTeacherMessage.sent_at.desc()).all()
        children = learners_for(current_user).filter(Learner.parent_id.isnot(None)).all()
        teachers = Teacher.query.all() if current_user.role == 'parent' else []
    return render_template('messages.html', received=received, sent=sent, contacts=contacts().all(),
                           meetings=meetings, children=children, teachers=teachers)


@app.route('/messages/send', methods=['POST'])
@login_required
def send_message():
    """Send message to another user"""
    receiver = forms.record(request.form, 'receiver_id', User, 'Recipient')
    has_written = Message.query.filter_by(sender_id=receiver.id, receiver_id=current_user.id).first()
    if not has_written and not contacts().filter(User.id == receiver.id).first():
        raise FormError('You cannot send a message to that person')
    message = Message(sender_id=current_user.id, receiver_id=receiver.id,
                      subject=forms.text(request.form, 'subject', max_length=200),
                      content=forms.text(request.form, 'content', 'Message'))
    file = request.files.get('attachment')
    if file and file.filename:
        file_info, error = file_handler.save_file(file, 'messages')
        if error:
            raise FormError(error)
        message.attachment = file_info['filename']
    db.session.add(message)
    db.session.commit()
    send_message_notification(receiver, current_user, message)
    flash('Message sent successfully!', 'success')
    return redirect(url_for('view_messages'))


@app.route('/messages/<int:message_id>/read', methods=['POST'])
@login_required
def read_message(message_id):
    message = Message.query.filter_by(id=message_id, receiver_id=current_user.id).first_or_404()
    if not message.is_read:
        message.is_read, message.read_at = True, local_now()
        db.session.commit()
    return jsonify({'success': True})


@app.route('/parent-teacher/meeting', methods=['POST'])
@login_required
@role_required('parent', 'teacher')
def request_meeting():
    """Request parent-teacher meeting"""
    profile = profile_of(current_user) or abort(403)
    learner = forms.record(request.form, 'learner_id', Learner)
    if not can_view_learner(current_user, learner.id):
        raise FormError('Choose one of your own learners')
    if current_user.role == 'parent':
        parent_id, teacher_id = profile.id, forms.record(request.form, 'teacher_id', Teacher).id
    else:
        parent_id, teacher_id = learner.parent_id, profile.id
        if not parent_id:
            raise FormError('No parent is linked to this learner yet')
    when = forms.date_time(request.form, 'meeting_date', required=False)
    if when and when < local_now():
        raise FormError('Choose a meeting time in the future')
    meeting = ParentTeacherMessage(
        parent_id=parent_id, teacher_id=teacher_id, learner_id=learner.id, subject='Meeting Request',
        message=forms.text(request.form, 'message'), sent_by=current_user.role, meeting_requested=True,
        meeting_date=when, meeting_status='requested')
    db.session.add(meeting)
    db.session.commit()

    receiver = meeting.teacher.user if current_user.role == 'parent' else meeting.parent.user
    notify_user(receiver, 'New Meeting Request',
                f'{current_user.full_name} has requested a parent-teacher meeting about {learner.user.full_name}.', 'meeting')
    flash('Meeting request sent successfully!', 'success')
    return redirect(url_for('view_messages'))


@app.route('/parent-teacher/meeting/<int:meeting_id>', methods=['POST'])
@login_required
@role_required('parent', 'teacher')
def update_meeting(meeting_id):
    """Confirm or cancel a meeting. Only the person who was asked can confirm."""
    meeting = db.get_or_404(ParentTeacherMessage, meeting_id)
    profile = profile_of(current_user)
    if not profile or profile.id != (meeting.parent_id if current_user.role == 'parent' else meeting.teacher_id):
        abort(404)
    status = forms.choice(request.form, 'status', ['confirmed', 'cancelled'])
    if status == 'confirmed' and meeting.sent_by == current_user.role:
        raise FormError('The other person needs to confirm this meeting')
    if meeting.meeting_status == 'cancelled':
        raise FormError('This meeting was already cancelled')
    meeting.meeting_status = status
    db.session.commit()
    other = meeting.teacher.user if current_user.role == 'parent' else meeting.parent.user
    notify_user(other, f'Meeting {status}', f'{current_user.full_name} has {status} the meeting about '
                f'{meeting.learner.user.full_name}.', 'meeting')
    flash(f'Meeting {status}.', 'success')
    return redirect(url_for('view_messages'))


# Reports

@app.route('/reports')
@login_required
def reports_dashboard():
    """Reports dashboard"""
    query = Report.query
    if current_user.role != 'admin':
        query = query.filter_by(generated_by=current_user.id)
    learners = [] if current_user.role == 'accountant' else learners_for(current_user).join(
        User, Learner.user_id == User.id).order_by(User.full_name).all()
    return render_template('reports.html', recent_reports=query.order_by(Report.generated_at.desc()).limit(10).all(),
                           learners=learners, classes=classes_for(current_user))


def save_report(filepath, title, report_type, parameters):
    """Record a generated report and send it"""
    if not filepath:
        abort(404)
    db.session.add(Report(title=title, report_type=report_type, generated_by=current_user.id,
                          parameters=json.dumps(parameters), file_path=filepath, format='PDF',
                          size=os.path.getsize(filepath)))
    db.session.commit()
    return send_file(filepath, as_attachment=True)


def term_and_year():
    year = forms.number(request.args, 'year', low=2000, high=2100, integer=True, default=int(current_year()))
    return forms.choice(request.args, 'term', TERMS, default=current_term()), str(year)


def own_class(class_id):
    if class_id not in class_ids_for(current_user):
        abort(404)
    return db.get_or_404(Class, class_id)


@app.route('/reports/<int:report_id>/download')
@login_required
def download_report(report_id):
    report = db.get_or_404(Report, report_id)
    if current_user.role != 'admin' and report.generated_by != current_user.id or not os.path.exists(report.file_path):
        abort(404)
    report.download_count = (report.download_count or 0) + 1
    db.session.commit()
    return send_file(report.file_path, as_attachment=True)


@app.route('/reports/generate/academic/<int:learner_id>')
@login_required
@role_required('admin', 'teacher', 'parent', 'learner')
def generate_academic_report(learner_id):
    """Generate academic report for learner"""
    if not can_view_learner(current_user, learner_id):
        abort(404)
    term, year = term_and_year()
    name = db.session.get(Learner, learner_id).user.full_name
    return save_report(report_generator.generate_academic_report(learner_id, term, year),
                       f'Academic Report - {name} - {term} {year}', 'academic',
                       {'learner_id': learner_id, 'term': term, 'year': year})


@app.route('/reports/generate/class/<int:class_id>')
@login_required
@role_required('admin', 'teacher')
def generate_class_report(class_id):
    """Generate class performance report"""
    cls = own_class(class_id)
    term, year = term_and_year()
    return save_report(report_generator.generate_class_report(class_id, term, year),
                       f'Class Report - {cls.name} - {term} {year}', 'class_performance',
                       {'class_id': class_id, 'term': term, 'year': year})


@app.route('/reports/generate/financial')
@login_required
@role_required('admin', 'accountant')
def generate_financial_report():
    """Generate financial report"""
    end = forms.day(request.args, 'end_date', required=False) or today()
    start = forms.day(request.args, 'start_date', required=False) or end.replace(month=1, day=1)
    if start > end:
        raise FormError('The start date must be before the end date')
    return save_report(report_generator.generate_financial_report(start, end),
                       f'Financial Report {start} to {end}', 'financial',
                       {'start_date': str(start), 'end_date': str(end)})


@app.route('/reports/generate/attendance/<int:class_id>')
@login_required
@role_required('admin', 'teacher')
def generate_attendance_report(class_id):
    """Generate monthly attendance report"""
    cls = own_class(class_id)
    month = forms.number(request.args, 'month', low=1, high=12, integer=True, default=today().month)
    year = forms.number(request.args, 'year', low=2000, high=2100, integer=True, default=today().year)
    return save_report(report_generator.generate_attendance_report(class_id, month, year),
                       f'Attendance Report - {cls.name} {month}/{year}', 'attendance',
                       {'class_id': class_id, 'month': month, 'year': year})


# Analytics

@app.route('/analytics')
@login_required
@role_required('admin', 'teacher')
def analytics_dashboard():
    """Advanced analytics dashboard"""
    return render_template('analytics.html', classes=classes_for(current_user))


ANALYTICS = {
    'overview': (analytics_service.get_overview_stats, ('admin', 'teacher')),
    'performance': (analytics_service.get_performance_metrics, ('admin', 'teacher')),
    'attendance': (analytics_service.get_attendance_analytics, ('admin', 'teacher')),
    'financial': (analytics_service.get_financial_analytics, ('admin', 'accountant')),
    'engagement': (analytics_service.get_engagement_metrics, ('admin', 'teacher')),
}


@app.route('/api/analytics/<any(overview, performance, attendance, financial, engagement):section>')
@login_required
def api_analytics(section):
    load, roles = ANALYTICS[section]
    if current_user.role not in roles:
        abort(403)
    return jsonify(load())


@app.route('/api/analytics/heatmap/<data_type>')
@login_required
@role_required('admin', 'teacher')
def api_analytics_heatmap(data_type):
    """Get heatmap data for visualization"""
    data = analytics_service.generate_heatmap_data(data_type)
    return jsonify(data) if data is not None else abort(404)


@app.route('/api/analytics/export')
@login_required
@role_required('admin', 'teacher')
def export_analytics():
    """Download the analytics as a CSV file"""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['Section', 'Item', 'Value'])

    def add(section, item, value):
        item = str(item)
        # A leading = + - @ would run as a formula in Excel
        writer.writerow([section, "'" + item if item[:1] in '=+-@' else item, value])

    for key, value in analytics_service.get_overview_stats().items():
        add('Overview', key.replace('_', ' '), value)
    performance = analytics_service.get_performance_metrics()
    for row in performance['subject_performance']:
        add('Average mark by subject (%)', row['subject'], row['avg_score'])
    for band, count in performance['grade_distribution'].items():
        add('Marks per band', band, count)
    attendance = analytics_service.get_attendance_analytics()
    add('Attendance', 'Overall rate (%)', attendance['overall_rate'])
    for row in attendance['chronic_absentees']:
        add('Below 80% attendance in 30 days', row['name'], row['rate'])
    if current_user.role == 'admin':
        for grade, amount in analytics_service.get_financial_analytics()['outstanding_by_grade'].items():
            add('Outstanding fees (R)', f'Grade {grade}', amount)
    return app.response_class('\ufeff' + out.getvalue(), mimetype='text/csv', headers={
        'Content-Disposition': f'attachment; filename=analytics_{today()}.csv'})


@app.route('/api/analytics/recommendations')
@login_required
def api_recommendations():
    """Get personalized recommendations"""
    return jsonify([{**{k: v for k, v in r.items() if k != 'endpoint'}, 'url': url_for(r['endpoint'])}
                    for r in analytics_service.get_recommendations(current_user)])


def prediction_response(result, error):
    if error:
        return jsonify({'success': False, 'error': error}), 400
    return jsonify({'success': True, 'prediction': result})


@app.route('/api/analytics/predict/<int:learner_id>')
@login_required
@role_required('admin', 'teacher', 'parent')
def api_predict_performance(learner_id):
    """Per-subject trend for a learner"""
    if not can_view_learner(current_user, learner_id):
        abort(404)
    return jsonify(analytics_service.predict_student_performance(learner_id))


@app.route('/api/analytics/predict/performance/<int:learner_id>')
@login_required
@role_required('admin', 'teacher', 'parent')
def predict_learner_performance(learner_id):
    if not can_view_learner(current_user, learner_id):
        abort(404)
    return prediction_response(*predictive_analytics.predict_performance(learner_id))


@app.route('/api/analytics/predict/dropout/<int:learner_id>')
@login_required
@role_required('admin', 'teacher')
def predict_dropout_risk(learner_id):
    if not can_view_learner(current_user, learner_id):
        abort(404)
    return prediction_response(*predictive_analytics.predict_dropout_risk(learner_id))


@app.route('/api/analytics/predict/class/<int:class_id>')
@login_required
@role_required('admin', 'teacher')
def predict_class_performance(class_id):
    """Generate predictions for entire class"""
    own_class(class_id)
    return jsonify({'success': True, 'predictions': predictive_analytics.generate_class_predictions(class_id)})


@app.route('/api/analytics/train', methods=['POST'])
@login_required
@role_required('admin')
def train_models():
    """Train the performance model"""
    success, message = predictive_analytics.train_performance_model()
    return jsonify({'success': success, 'message': message})


@app.route('/api/analytics/insights')
@login_required
@role_required('admin')
def get_ai_insights():
    return jsonify({'success': True, 'insights': predictive_analytics.get_analytics_insights()})


# Plagiarism checks

def reviewable_submission(submission_id):
    submission = db.get_or_404(Submission, submission_id)
    if current_user.role != 'admin':
        own_assignment(submission.assignment_id)
    return submission


@app.route('/api/plagiarism/check/<int:submission_id>', methods=['POST'])
@login_required
@role_required('teacher', 'admin')
def check_plagiarism(submission_id):
    """Check submission for plagiarism"""
    reviewable_submission(submission_id)
    _, error = plagiarism_detector.analyze_submission(submission_id)
    if error:
        return jsonify({'success': False, 'error': error}), 400
    return jsonify({'success': True, 'report': plagiarism_detector.get_plagiarism_report(submission_id)})


@app.route('/api/plagiarism/report/<int:submission_id>')
@login_required
@role_required('teacher', 'admin')
def get_plagiarism_report(submission_id):
    """Get detailed plagiarism report"""
    reviewable_submission(submission_id)
    report = plagiarism_detector.get_plagiarism_report(submission_id)
    if not report:
        return jsonify({'success': False, 'error': 'Report not found'}), 404
    return jsonify({'success': True, 'report': report})


# Files

def may_open(path):
    """Uploads are private: check who is allowed to open each kind"""
    parts = path.split('/')
    if len(parts) == 2 and parts[0] == 'profiles':
        return True
    if len(parts) == 2 and parts[0] == 'messages':
        return Message.query.filter(Message.attachment == parts[1], or_(
            Message.sender_id == current_user.id, Message.receiver_id == current_user.id)).first() is not None
    if len(parts) != 3 or not parts[1].isdigit():
        return False
    kind, owner = parts[0], int(parts[1])
    if kind == 'assignments':
        assignment = db.session.get(Assignment, owner)
        return bool(assignment and assignment.class_id in class_ids_for(current_user)
                    and (assignment.is_published or current_user.role in ('admin', 'teacher')))
    if kind == 'submissions':
        submission = db.session.get(Submission, owner)
        return bool(submission and current_user.role != 'accountant'
                    and can_view_learner(current_user, submission.learner_id))
    if kind == 'receipts':
        fee = db.session.get(Fee, owner)
        return bool(fee and current_user.role in ('admin', 'accountant', 'parent', 'learner')
                    and can_view_learner(current_user, fee.learner_id))
    if kind == 'users':
        return current_user.role == 'admin' or owner == current_user.id
    return False


@app.route('/uploads/<path:filename>')
@login_required
def serve_file(filename):
    """Serve uploaded files"""
    if not may_open(filename):
        abort(404)
    inline = filename.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.pdf'))
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename, as_attachment=not inline)


@app.route('/api/upload', methods=['POST'])
@login_required
def upload_file():
    """Generic upload into the user's own folder"""
    file_info, error = file_handler.save_file(request.files.get('file'), f'users/{current_user.id}')
    if error:
        return jsonify({'success': False, 'error': error}), 400
    del file_info['path']
    return jsonify({'success': True, **file_info,
                    'url': url_for('serve_file', filename=f"users/{current_user.id}/{file_info['filename']}")})


@app.route('/api/upload/profile', methods=['POST'])
@login_required
def upload_profile_picture():
    """Upload profile picture"""
    file_info, error = file_handler.save_profile_picture(request.files.get('file'), current_user.id)
    if error:
        raise FormError(error)
    current_user.profile_picture = file_info['filename']
    db.session.commit()
    if request.form.get('page'):
        flash('Profile picture updated.', 'success')
        return redirect(url_for('profile'))
    return jsonify({'success': True, 'filename': file_info['filename']})


# SMS

@app.route('/api/sms/send', methods=['POST'])
@login_required
@role_required('admin', 'teacher')
def send_sms():
    """Send SMS notification"""
    data = request.get_json(silent=True) or {}
    message_id, error = sms_service.send_sms(forms.text(data, 'phone'), forms.text(data, 'message'),
                                             current_user.id, data.get('type', 'general'))
    if error:
        return jsonify({'success': False, 'error': error}), 400
    return jsonify({'success': True, 'message_id': message_id})


@app.route('/api/sms/bulk', methods=['POST'])
@login_required
@role_required('admin')
def send_bulk_sms():
    """Send bulk SMS"""
    data = request.get_json(silent=True) or {}
    phones = data.get('phones')
    if not isinstance(phones, list) or not phones:
        raise FormError('Phones must be a list of numbers')
    results = sms_service.send_bulk_sms(phones, forms.text(data, 'message'))
    return jsonify({'success': any(r['success'] for r in results), 'results': results})


# Payments

def payable_fee(data):
    fee = forms.record(data, 'fee_id', Fee)
    if current_user.role not in ('learner', 'parent') or not can_view_learner(current_user, fee.learner_id):
        abort(404)
    return fee


@app.route('/payments')
@login_required
def payments():
    """Payment portal"""
    if current_user.role in ('admin', 'accountant'):
        return redirect(url_for('manage.fees'))
    if current_user.role == 'teacher':
        abort(403)
    ids = [l.id for l in learners_for(current_user)]
    fees = Fee.query.filter(Fee.learner_id.in_(ids)).order_by(Fee.due_date.desc()).all()
    transactions = PaymentTransaction.query.join(Fee).filter(Fee.learner_id.in_(ids)).order_by(
        PaymentTransaction.created_at.desc()).all()
    return render_template('payments.html', fees=fees, transactions=transactions,
                           gateways=payment_service.available_gateways(), **fee_totals(fees))


@app.route('/payment/eft', methods=['POST'])
@login_required
def submit_eft():
    """Report an EFT payment, with proof, for the accountant to confirm"""
    fee = payable_fee(request.form)
    reference = forms.text(request.form, 'reference', max_length=100)
    amount, error = payment_service.parse_amount(request.form.get('amount'), fee)
    if error:
        raise FormError(error)
    file, proof = request.files.get('proof'), None
    if file and file.filename:
        file_info, error = file_handler.save_receipt(file, fee.id)
        if error:
            raise FormError(error)
        proof = file_info['filename']
    payment_service.submit_eft(fee, current_user.id, amount, reference, proof)
    flash('Payment submitted. The school will confirm it once the money arrives.', 'success')
    return redirect(url_for('payments'))


@app.route('/payment/create', methods=['POST'])
@login_required
def create_payment():
    """Start an online payment"""
    data = request.get_json(silent=True) or {}
    fee = payable_fee(data)
    result, error = payment_service.process_fee_payment(
        fee.id, current_user.id, data.get('amount'), data.get('payment_method', 'stripe'),
        return_url=url_for('paypal_return', _external=True), cancel_url=url_for('payments', _external=True))
    if error:
        return jsonify({'success': False, 'error': error}), 400
    return jsonify({'success': True, 'payment': result})


def own_payment(transaction_id):
    return PaymentTransaction.query.filter_by(transaction_id=transaction_id, user_id=current_user.id).first_or_404()


@app.route('/payment/confirm/<payment_intent_id>', methods=['GET', 'POST'])
@login_required
def confirm_payment(payment_intent_id):
    """Confirm Stripe payment"""
    own_payment(payment_intent_id)
    success, result = payment_service.confirm_stripe_payment(payment_intent_id)
    if request.method == 'GET':
        flash('Payment received. Thank you!' if success else f'Payment not completed. {result}',
              'success' if success else 'danger')
        return redirect(url_for('payments'))
    if success:
        return jsonify({'success': True, 'payment': result})
    return jsonify({'success': False, 'error': str(result)}), 400


@app.route('/payment/stripe/return')
@login_required
def stripe_return():
    """Stripe sends the payer back here with ?payment_intent="""
    return redirect(url_for('confirm_payment', payment_intent_id=forms.text(request.args, 'payment_intent')))


@app.route('/payment/paypal/return')
@login_required
def paypal_return():
    """PayPal sends the payer back here after approval"""
    payment_id = forms.text(request.args, 'paymentId')
    own_payment(payment_id)
    success, result = payment_service.execute_paypal_payment(payment_id, forms.text(request.args, 'PayerID'))
    flash('Payment received. Thank you!' if success else f'Payment not completed. {result}',
          'success' if success else 'danger')
    return redirect(url_for('payments'))


@app.route('/payment/webhook/stripe', methods=['POST'])
@csrf.exempt
def stripe_webhook():
    """Handle Stripe webhook"""
    success, _ = payment_service.handle_stripe_webhook(request.data, request.headers.get('Stripe-Signature'))
    return (jsonify({'status': 'success'}), 200) if success else (jsonify({'status': 'error'}), 400)


@app.route('/payment/history')
@login_required
def payment_history():
    """Get payment history"""
    return jsonify({'success': True, 'history': payment_service.get_payment_history(current_user.id)})


@app.route('/payment/<int:transaction_pk>/receipt')
@login_required
def payment_receipt(transaction_pk):
    """Download a PDF receipt"""
    transaction = db.get_or_404(PaymentTransaction, transaction_pk)
    allowed = current_user.role in ('admin', 'accountant') or (
        current_user.role in ('parent', 'learner') and transaction.fee
        and can_view_learner(current_user, transaction.fee.learner_id))
    if not allowed or transaction.status != 'completed':
        abort(404)
    return send_file(report_generator.generate_payment_receipt(transaction), as_attachment=True)


# Virtual classes

@app.route('/virtual-class')
@login_required
def virtual_class():
    """Virtual classroom portal"""
    if current_user.role == 'accountant':
        abort(403)
    classes = classes_for(current_user) if current_user.role in ('admin', 'teacher') else []
    return render_template('virtual_class.html', upcoming_classes=video_service.get_upcoming_classes(current_user),
                           past_classes=video_service.get_past_classes(current_user), classes=classes,
                           subjects=Subject.query.order_by(Subject.name).all(),
                           teachers=Teacher.query.all() if current_user.role == 'admin' else [],
                           platforms=video_service.available_platforms())


@app.route('/virtual-class/create', methods=['POST'])
@login_required
@role_required('teacher', 'admin')
def create_virtual_class():
    """Create a virtual class"""
    data = request.form
    cls = forms.record(data, 'class_id', Class)
    if cls.id not in class_ids_for(current_user):
        raise FormError('You do not teach that class')
    teacher = profile_of(current_user) if current_user.role == 'teacher' else forms.record(data, 'teacher_id', Teacher)
    subject = forms.record(data, 'subject_id', Subject, required=False)
    start_time = forms.date_time(data, 'start_time')
    duration = forms.number(data, 'duration', low=5, high=480, integer=True, default=60)
    if start_time < local_now():
        raise FormError('Choose a start time in the future')
    created, error = video_service.schedule_virtual_class(
        class_id=cls.id, subject_id=subject.id if subject else None, teacher_id=teacher.id if teacher else None,
        title=forms.text(data, 'title', max_length=200), start_time=start_time, duration=duration,
        platform=data.get('platform', 'link'), meeting_url=forms.text(data, 'meeting_url', required=False, max_length=500))
    if error:
        raise FormError(error)
    if wants_json():
        return jsonify({'success': True, 'virtual_class': {
            'id': created.id, 'meeting_url': created.meeting_url, 'meeting_id': created.meeting_id,
            'password': created.meeting_password}})
    flash('Virtual class scheduled.', 'success')
    return redirect(url_for('virtual_class'))


@app.route('/virtual-class/<int:class_id>/cancel', methods=['POST'])
@login_required
@role_required('teacher', 'admin')
def cancel_virtual_class(class_id):
    lesson = video_service.visible_classes(current_user).filter(VirtualClass.id == class_id).first_or_404()
    if current_user.role == 'teacher' and lesson.teacher.user_id != current_user.id:
        abort(403)
    lesson.is_active = False
    db.session.commit()
    flash('Virtual class cancelled.', 'success')
    return redirect(url_for('virtual_class'))


@app.route('/virtual-class/join/<int:class_id>', methods=['POST'])
@login_required
def join_virtual_class(class_id):
    """Record attendance and open the meeting"""
    lesson = video_service.visible_classes(current_user).filter(VirtualClass.id == class_id).first_or_404()
    if current_user.role == 'learner':
        video_service.track_attendance(lesson.id, profile_of(current_user).id)
    if wants_json():
        return jsonify({'success': True, 'meeting_url': lesson.meeting_url, 'password': lesson.meeting_password})
    return redirect(lesson.meeting_url)


@app.route('/virtual-class/upcoming')
@login_required
def upcoming_virtual_classes():
    """Get upcoming virtual classes"""
    return jsonify({'success': True, 'classes': [{
        'id': c.id, 'title': c.title, 'start_time': c.start_time.isoformat(), 'duration': c.duration,
        'meeting_url': c.meeting_url, 'platform': c.platform
    } for c in video_service.get_upcoming_classes(current_user)]})


# Profile and marks

@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    """User profile page"""
    if request.method == 'POST':
        data = request.form
        if data.get('action') == 'password':
            if not current_user.check_password(data.get('current_password') or ''):
                raise FormError('Your current password is not correct')
            new = data.get('new_password') or ''
            if len(new) < 8:
                raise FormError('The new password needs at least 8 characters')
            if new != data.get('confirm_password'):
                raise FormError('The new passwords do not match')
            current_user.set_password(new)
            flash('Password changed.', 'success')
        else:
            email = forms.text(data, 'email', max_length=120)
            if '@' not in email:
                raise FormError('Enter a valid email address')
            if User.query.filter(User.email == email, User.id != current_user.id).first():
                raise FormError('That email address is already in use')
            current_user.email = email
            current_user.phone = forms.text(data, 'phone', required=False, max_length=20)
            current_user.address = forms.text(data, 'address', required=False)
            current_user.email_notifications = data.get('email_notifications') == 'on'
            flash('Profile saved.', 'success')
        db.session.commit()
        return redirect(url_for('profile'))
    return render_template('profile.html')


@app.route('/grades')
@login_required
def view_grades():
    """Marks for the learners this user may see"""
    if current_user.role == 'accountant':
        abort(403)
    classes = classes_for(current_user) if current_user.role in ('admin', 'teacher') else []
    query = Grade.query.filter(Grade.learner_id.in_([l.id for l in learners_for(current_user)]))
    class_id = request.args.get('class_id', type=int)
    if class_id:
        query = query.join(Learner, Grade.learner_id == Learner.id).filter(Learner.class_id == class_id)
    grades = query.order_by(Grade.date.desc(), Grade.id.desc()).limit(500).all()
    return render_template('grades.html', grades=grades, classes=classes, class_id=class_id)


# Create the tables and first-run data
init_db(app)


if __name__ == '__main__':
    app.run(debug=os.environ.get('FLASK_DEBUG') == '1', host=os.environ.get('HOST', '127.0.0.1'),
            port=int(os.environ.get('PORT', 5000)))
