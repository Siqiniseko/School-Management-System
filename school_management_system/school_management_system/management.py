"""Day-to-day school administration: people, classes, registers, marks, fees and notices."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

import forms
from access import can_view_learner, classes_for, learners_for, role_required, subjects_for_class
from database import grade_letter
from email_service import send_attendance_alert, send_grade_notification, send_welcome_email
from forms import FormError
from models import (db, User, Teacher, Learner, Parent, Class, ClassSubject, Subject, Attendance, Fee,
                    Grade, Notification, PaymentTransaction, TimetableEntry)
from timeutils import current_term, current_year, local_now, today

manage = Blueprint('manage', __name__)

ROLES = ['learner', 'parent', 'teacher', 'accountant', 'admin']
STATUSES = ['present', 'absent', 'late', 'excused']
TERMS = ['Term 1', 'Term 2', 'Term 3', 'Term 4']
ASSESSMENT_TYPES = ['homework', 'project', 'test', 'exam']


# People

@manage.route('/users')
@login_required
@role_required('admin')
def users():
    role, q = request.args.get('role'), (request.args.get('q') or '').strip()
    query = User.query
    if role in ROLES:
        query = query.filter_by(role=role)
    if q:
        query = query.filter(or_(User.full_name.ilike(f'%{q}%'), User.username.ilike(f'%{q}%'), User.email.ilike(f'%{q}%')))
    return render_template('users.html', users=query.order_by(User.full_name).all(), role=role, q=q, roles=ROLES)


def unique(model, column, value, label, row_id=None):
    if value and model.query.filter(getattr(model, column) == value, model.id != (row_id or 0)).first():
        raise FormError(f'{label} "{value}" is already in use')
    return value


def save_user(user):
    data = request.form
    is_new = user.id is None
    if is_new:
        user.role = forms.choice(data, 'role', ROLES)
    with db.session.no_autoflush:
        user.full_name = forms.text(data, 'full_name', max_length=100)
        user.username = unique(User, 'username', forms.text(data, 'username', max_length=80), 'Username', user.id)
        user.email = unique(User, 'email', forms.text(data, 'email', max_length=120), 'Email', user.id)
        if '@' not in user.email:
            raise FormError('Enter a valid email address')
        user.phone = forms.text(data, 'phone', required=False, max_length=20)
        password = data.get('password') or ''
        if is_new or password:
            if len(password) < 8:
                raise FormError('The password needs at least 8 characters')
            user.set_password(password)
    db.session.add(user)
    db.session.flush()

    if user.role == 'teacher':
        profile = user.teacher_profile or Teacher(user_id=user.id)
        profile.employee_id = unique(Teacher, 'employee_id', forms.text(data, 'employee_id', 'Employee number', max_length=20),
                                     'Employee number', profile.id)
        profile.qualification = forms.text(data, 'qualification', required=False, max_length=200)
        profile.department = forms.text(data, 'department', required=False, max_length=100)
        db.session.add(profile)
    elif user.role == 'learner':
        profile = user.learner_profile or Learner(user_id=user.id, enrollment_date=today())
        profile.student_number = unique(Learner, 'student_number', forms.text(data, 'student_number', max_length=20),
                                        'Student number', profile.id)
        cls = forms.record(data, 'class_id', Class)
        parent = forms.record(data, 'parent_id', Parent, required=False)
        profile.class_id, profile.grade = cls.id, cls.grade
        profile.parent_id = parent.id if parent else None
        profile.date_of_birth = forms.day(data, 'date_of_birth', required=False)
        profile.emergency_contact = forms.text(data, 'emergency_contact', required=False, max_length=20)
        profile.medical_conditions = forms.text(data, 'medical_conditions', required=False)
        db.session.add(profile)
    elif user.role == 'parent':
        profile = user.parent_profile or Parent(user_id=user.id)
        profile.relationship = forms.text(data, 'relationship', required=False, max_length=50)
        profile.occupation = forms.text(data, 'occupation', required=False, max_length=100)
        db.session.add(profile)
    db.session.commit()


def user_form(user, role):
    return render_template('user_form.html', user=user, role=role, roles=ROLES,
                           classes=Class.query.order_by(Class.grade, Class.name).all(),
                           parents=Parent.query.join(User).order_by(User.full_name).all())


@manage.route('/users/new', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def new_user():
    if request.method == 'POST':
        user = User()
        save_user(user)
        send_welcome_email(user)
        flash(f'{user.full_name} added.', 'success')
        return redirect(url_for('manage.users', role=user.role))
    role = request.args.get('role')
    return user_form(None, role if role in ROLES else 'learner')


@manage.route('/users/<int:user_id>', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def edit_user(user_id):
    user = db.get_or_404(User, user_id)
    if request.method == 'POST':
        save_user(user)
        flash('Changes saved.', 'success')
        return redirect(url_for('manage.users', role=user.role))
    return user_form(user, user.role)


@manage.route('/users/<int:user_id>/toggle', methods=['POST'])
@login_required
@role_required('admin')
def toggle_user(user_id):
    """Block or restore an account. Accounts are never deleted, so marks and payments keep their history."""
    user = db.get_or_404(User, user_id)
    if user.id == current_user.id:
        raise FormError('You cannot deactivate your own account')
    user.is_active = not user.is_active
    db.session.commit()
    flash(f"{user.full_name} is now {'active' if user.is_active else 'deactivated'}.", 'success')
    return redirect(url_for('manage.users', role=user.role))


@manage.route('/learners')
@login_required
@role_required('admin', 'teacher')
def learners():
    class_id, q = request.args.get('class_id', type=int), (request.args.get('q') or '').strip()
    query = learners_for(current_user).join(User, Learner.user_id == User.id)
    if class_id:
        query = query.filter(Learner.class_id == class_id)
    if q:
        query = query.filter(or_(User.full_name.ilike(f'%{q}%'), Learner.student_number.ilike(f'%{q}%')))
    return render_template('learners.html', learners=query.order_by(User.full_name).all(),
                           classes=classes_for(current_user), class_id=class_id, q=q)


@manage.route('/learners/<int:learner_id>')
@login_required
@role_required('admin', 'teacher', 'parent')
def learner(learner_id):
    if not can_view_learner(current_user, learner_id):
        abort(404)
    row = db.session.get(Learner, learner_id)
    records = row.attendance_records.order_by(Attendance.date.desc()).all()
    counts = {s: sum(r.status == s for r in records) for s in STATUSES}
    return render_template('learner_detail.html', learner=row, counts=counts, records=records[:30], total=len(records),
                           grades=row.grades.order_by(Grade.date.desc(), Grade.id.desc()).all(),
                           fees=row.fee_records.all() if current_user.role != 'teacher' else [])


# Classes and subjects

@manage.route('/classes', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def classes():
    if request.method == 'POST':
        data = request.form
        row = forms.record(data, 'id', Class, 'Class', required=False) or Class(academic_year=current_year())
        with db.session.no_autoflush:
            row.name = unique(Class, 'name', forms.text(data, 'name', max_length=20), 'Class name', row.id)
            row.grade = forms.number(data, 'grade', low=0, high=12, integer=True)
            row.section = forms.text(data, 'section', required=False, max_length=5)
            row.room_number = forms.text(data, 'room_number', 'Room', required=False, max_length=10)
            row.capacity = forms.number(data, 'capacity', low=1, high=500, integer=True, default=30)
            teacher = forms.record(data, 'teacher_id', Teacher, required=False)
            row.teacher_id = teacher.id if teacher else None
        db.session.add(row)
        if row.id:
            for member in row.learners:
                member.grade = row.grade
        db.session.commit()
        flash(f'{row.name} saved.', 'success')
        return redirect(url_for('manage.classes'))
    return render_template('classes.html', classes=Class.query.order_by(Class.grade, Class.name).all(),
                           teachers=Teacher.query.all(), subjects=Subject.query.order_by(Subject.name).all(),
                           edit=db.session.get(Class, request.args.get('edit', 0, type=int)))


@manage.route('/classes/<int:class_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_class(class_id):
    row = db.get_or_404(Class, class_id)
    used = row.learners.count() or row.assignments.count() or row.virtual_classes.count() or \
        Attendance.query.filter_by(class_id=row.id).count()
    if used:
        raise FormError(f'{row.name} still has learners or records, so it cannot be deleted')
    ClassSubject.query.filter_by(class_id=row.id).delete()
    TimetableEntry.query.filter_by(class_id=row.id).delete()
    db.session.delete(row)
    db.session.commit()
    flash(f'{row.name} deleted.', 'success')
    return redirect(url_for('manage.classes'))


@manage.route('/classes/<int:class_id>/subjects', methods=['POST'])
@login_required
@role_required('admin')
def class_subject(class_id):
    """Add a subject to a class or change its teacher, or remove it with remove=1"""
    row = db.get_or_404(Class, class_id)
    subject = forms.record(request.form, 'subject_id', Subject)
    link = ClassSubject.query.filter_by(class_id=row.id, subject_id=subject.id).first()
    if request.form.get('remove'):
        if link:
            db.session.delete(link)
    else:
        teacher = forms.record(request.form, 'teacher_id', Teacher)
        link = link or ClassSubject(class_id=row.id, subject_id=subject.id)
        link.teacher_id = teacher.id
        db.session.add(link)
    db.session.commit()
    flash(f'{row.name} subjects updated.', 'success')
    return redirect(url_for('manage.classes', edit=row.id))


@manage.route('/subjects', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def subjects():
    if request.method == 'POST':
        data = request.form
        row = forms.record(data, 'id', Subject, 'Subject', required=False) or Subject()
        with db.session.no_autoflush:
            row.name = unique(Subject, 'name', forms.text(data, 'name', max_length=100), 'Subject', row.id)
            row.code = unique(Subject, 'code', forms.text(data, 'code', max_length=20), 'Code', row.id)
            row.credits = forms.number(data, 'credits', required=False, low=0, high=100, integer=True)
            row.description = forms.text(data, 'description', required=False)
        db.session.add(row)
        db.session.commit()
        flash(f'{row.name} saved.', 'success')
        return redirect(url_for('manage.subjects'))
    return render_template('subjects.html', subjects=Subject.query.order_by(Subject.name).all(),
                           edit=db.session.get(Subject, request.args.get('edit', 0, type=int)))


@manage.route('/subjects/<int:subject_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_subject(subject_id):
    row = db.get_or_404(Subject, subject_id)
    if row.classes.count() or row.grades.count() or row.assignments.count() or row.timetable_entries.count() or \
            row.virtual_classes.count():
        raise FormError(f'{row.name} is in use, so it cannot be deleted')
    db.session.delete(row)
    db.session.commit()
    flash(f'{row.name} deleted.', 'success')
    return redirect(url_for('manage.subjects'))


# Attendance

def chosen_class(class_id):
    """The requested class if the user teaches it, otherwise their first class"""
    options = classes_for(current_user)
    return options, next((c for c in options if c.id == class_id), options[0] if options else None)


@manage.route('/attendance', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'teacher')
def attendance():
    options, cls = chosen_class(request.values.get('class_id', type=int))
    date = forms.day(request.values, 'date', required=False) or today()
    if not cls:
        return render_template('attendance.html', classes=[], cls=None, date=date, rows=[], statuses=STATUSES, saved=False)
    members = cls.learners.join(User).filter(User.is_active.is_(True)).order_by(User.full_name).all()
    existing = {a.learner_id: a for a in Attendance.query.filter_by(class_id=cls.id, date=date, period=None)}

    if request.method == 'POST':
        if request.form.get('class_id', type=int) != cls.id:
            abort(404)
        if date > today():
            raise FormError('You cannot mark a register for a future date')
        alerts = []
        for member in members:
            status = request.form.get(f'status_{member.id}')
            if status not in STATUSES:
                raise FormError(f'Choose a status for {member.user.full_name}')
            record = existing.get(member.id) or Attendance(learner_id=member.id, class_id=cls.id, date=date)
            if status == 'absent' and record.status != 'absent':
                alerts.append(member)
            record.status, record.marked_by, record.marked_at = status, current_user.id, local_now()
            record.remarks = forms.text(request.form, f'remarks_{member.id}', 'Remark', required=False)
            db.session.add(record)
        for member in alerts:
            if member.parent:
                db.session.add(Notification(
                    title='Attendance alert', type='attendance', target_user_id=member.parent.user_id,
                    message=f'{member.user.full_name} was marked absent on {date:%d %B %Y}.', created_by=current_user.id))
        db.session.commit()
        for member in alerts:
            send_attendance_alert(member, {'status': 'absent', 'date': f'{date:%d %B %Y}'})
        flash(f'Register saved for {cls.name}, {date:%d %B %Y}.', 'success')
        return redirect(url_for('manage.attendance', class_id=cls.id, date=date))

    return render_template('attendance.html', classes=options, cls=cls, date=date, statuses=STATUSES,
                           rows=[(m, existing.get(m.id)) for m in members], saved=bool(existing))


# Marks

@manage.route('/marks', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'teacher')
def marks():
    """Capture one assessment for a whole class"""
    options, cls = chosen_class(request.values.get('class_id', type=int))
    class_subjects = subjects_for_class(current_user, cls.id) if cls else []
    members = cls.learners.join(User).filter(User.is_active.is_(True)).order_by(User.full_name).all() if cls else []

    if request.method == 'POST':
        data = request.form
        if not cls or data.get('class_id', type=int) != cls.id:
            abort(404)
        subject = forms.record(data, 'subject_id', Subject)
        if subject not in class_subjects:
            raise FormError(f'You do not teach {subject.name} to {cls.name}')
        kind = forms.choice(data, 'assessment_type', ASSESSMENT_TYPES)
        max_score = forms.number(data, 'max_score', 'Maximum mark', low=1, high=1000)
        weight = forms.number(data, 'weight', low=0.1, high=100, default=1.0)
        date = forms.day(data, 'date')
        if date > today():
            raise FormError('The assessment date cannot be in the future')
        saved = []
        for member in members:
            score = forms.number(data, f'score_{member.id}', f'Mark for {member.user.full_name}',
                                 required=False, low=0, high=max_score)
            if score is None:
                continue
            grade = Grade(learner_id=member.id, subject_id=subject.id, assessment_type=kind, score=score,
                          max_score=max_score, weight=weight, term=forms.choice(data, 'term', TERMS, default=current_term(date)),
                          academic_year=str(date.year), date=date, recorded_by=current_user.id,
                          remarks=forms.text(data, f'remarks_{member.id}', 'Remark', required=False),
                          grade_letter=grade_letter(score / max_score * 100))
            db.session.add(grade)
            saved.append((member, grade))
        if not saved:
            raise FormError('Enter at least one mark')
        db.session.commit()
        for member, grade in saved:
            send_grade_notification(member, grade)
        flash(f'{len(saved)} mark(s) saved for {subject.name}.', 'success')
        return redirect(url_for('view_grades', class_id=cls.id))

    return render_template('marks.html', classes=options, cls=cls, subjects=class_subjects, learners=members)


@manage.route('/marks/<int:grade_id>/delete', methods=['POST'])
@login_required
@role_required('admin', 'teacher')
def delete_mark(grade_id):
    grade = db.get_or_404(Grade, grade_id)
    if current_user.role != 'admin' and grade.recorded_by != current_user.id:
        abort(403)
    if grade.submission_id:
        raise FormError('This mark comes from an assignment. Change it on the assignment page.')
    db.session.delete(grade)
    db.session.commit()
    flash('Mark deleted.', 'success')
    return redirect(url_for('view_grades', class_id=grade.learner.class_id))


# Fees

@manage.route('/fees')
@login_required
@role_required('admin', 'accountant')
def fees():
    status, q = request.args.get('status'), (request.args.get('q') or '').strip()
    query = Fee.query.join(Learner, Fee.learner_id == Learner.id).join(User, Learner.user_id == User.id)
    if status == 'overdue':
        query = query.filter(Fee.status != 'paid', Fee.due_date < today())
    elif status in ('pending', 'partial', 'paid'):
        query = query.filter(Fee.status == status)
    if q:
        query = query.filter(or_(User.full_name.ilike(f'%{q}%'), Learner.student_number.ilike(f'%{q}%')))
    return render_template('fees.html', fees=query.order_by(User.full_name, Fee.due_date).all(), status=status, q=q,
                           pending=PaymentTransaction.query.filter_by(status='pending', payment_gateway='manual').order_by(
                               PaymentTransaction.created_at).all(),
                           classes=Class.query.order_by(Class.grade, Class.name).all(),
                           learners=Learner.query.join(User).order_by(User.full_name).all())


@manage.route('/fees/create', methods=['POST'])
@login_required
@role_required('admin', 'accountant')
def create_fee():
    """Charge one learner or a whole class"""
    data = request.form
    target = str(data.get('target') or '')
    kind, _, row_id = target.partition(':')
    if kind == 'class' and row_id.isdigit():
        targets = db.get_or_404(Class, int(row_id)).learners.join(User).filter(User.is_active.is_(True)).all()
    elif kind == 'learner' and row_id.isdigit():
        targets = [db.get_or_404(Learner, int(row_id))]
    else:
        raise FormError('Choose a learner or class to charge')
    if not targets:
        raise FormError('That class has no learners')
    amount = round(forms.number(data, 'amount', low=1, high=10_000_000), 2)
    fee_type, due = forms.text(data, 'fee_type', max_length=50), forms.day(data, 'due_date')
    for target in targets:
        db.session.add(Fee(learner_id=target.id, fee_type=fee_type, amount=amount, paid_amount=0, status='pending',
                           due_date=due, term=forms.choice(data, 'term', TERMS, default=current_term()),
                           academic_year=str(due.year), recorded_by=current_user.id))
    db.session.commit()
    flash(f'{fee_type} fee added for {len(targets)} learner(s).', 'success')
    return redirect(url_for('manage.fees'))


@manage.route('/fees/<int:fee_id>/pay', methods=['POST'])
@login_required
@role_required('admin', 'accountant')
def record_payment(fee_id):
    fee = db.get_or_404(Fee, fee_id)
    transaction, error = current_app.extensions['school']['payments'].record_payment(
        fee, current_user.id, request.form.get('amount'),
        forms.choice(request.form, 'method', ['cash', 'card', 'eft']),
        forms.text(request.form, 'reference', required=False, max_length=100))
    if error:
        raise FormError(error)
    flash(f'R{transaction.amount:,.2f} recorded for {fee.learner.user.full_name}.', 'success')
    return redirect(url_for('manage.fees'))


@manage.route('/payments/<int:transaction_id>/review', methods=['POST'])
@login_required
@role_required('admin', 'accountant')
def review_payment(transaction_id):
    transaction = db.get_or_404(PaymentTransaction, transaction_id)
    approve = forms.choice(request.form, 'decision', ['approve', 'reject']) == 'approve'
    done, error = current_app.extensions['school']['payments'].review_eft(transaction, approve, current_user.id)
    if not done:
        raise FormError(error)
    outcome = 'confirmed' if approve else 'could not be confirmed. Please contact the school office'
    db.session.add(Notification(title='School fees payment', type='payment', target_user_id=transaction.user_id,
                                message=f'Your payment of R{transaction.amount:,.2f} (ref {transaction.reference}) {outcome}.',
                                created_by=current_user.id))
    db.session.commit()
    flash('Payment confirmed.' if approve else 'Payment rejected.', 'success')
    return redirect(url_for('manage.fees'))


# Notices

@manage.route('/notices', methods=['POST'])
@login_required
@role_required('admin')
def create_notice():
    data = request.form
    expiry = forms.day(data, 'expiry_date', required=False)
    if expiry and expiry < today():
        raise FormError('The expiry date is already past')
    db.session.add(Notification(title=forms.text(data, 'title', max_length=200), message=forms.text(data, 'message'),
                                type=forms.choice(data, 'type', ['general', 'event', 'important']),
                                target_role=forms.choice(data, 'target_role', ['all'] + ROLES, 'Audience'),
                                expiry_date=expiry, created_by=current_user.id))
    db.session.commit()
    flash('Notice published.', 'success')
    return redirect(url_for('view_notifications'))


@manage.route('/notices/<int:notice_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def remove_notice(notice_id):
    notice = Notification.query.filter_by(id=notice_id, target_user_id=None).first_or_404()
    notice.is_active = False
    db.session.commit()
    flash('Notice removed.', 'success')
    return redirect(url_for('view_notifications'))
