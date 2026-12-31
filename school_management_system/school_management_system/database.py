import random
from datetime import datetime, time, timedelta

from config import Config
from models import (db, User, Teacher, Learner, Parent, Class, ClassSubject, Subject, Fee, Notification,
                    Assignment, Attendance, Grade, PaymentTransaction, TimetableEntry)
from timeutils import current_term, current_year, local_now, today


def init_db(app):
    """Create the tables and, on a first run, the starting data"""
    with app.app_context():
        db.create_all()
        if User.query.count() == 0:
            if app.config['DEMO_MODE']:
                seed_database()
            else:
                create_admin()


def create_admin():
    """First run for a real school: one admin account and nothing else"""
    if not Config.ADMIN_PASSWORD:
        raise RuntimeError('Set ADMIN_PASSWORD before the first start with DEMO_MODE=0.')
    admin = User(username=Config.ADMIN_USERNAME, email=Config.ADMIN_EMAIL, role='admin',
                 full_name='System Administrator')
    admin.set_password(Config.ADMIN_PASSWORD)
    db.session.add(admin)
    db.session.commit()
    print(f'Created admin account "{admin.username}".')


def add_user(role, username, password, full_name, email, phone=None):
    user = User(username=username, email=email, role=role, full_name=full_name, phone=phone)
    user.set_password(password)
    db.session.add(user)
    db.session.flush()
    return user


def seed_database():
    """Sample school for demo mode. Dates are relative to today so the demo never goes stale."""
    rng = random.Random(7)
    year, term, day = current_year(), current_term(), today()

    admin = add_user('admin', 'admin', 'admin123', 'System Administrator', 'admin@school.com', '0123456789')
    add_user('accountant', 'finance.officer', 'account123', 'Ms. Finance Officer', 'finance@school.com', '0112345678')

    teachers = {}
    for key, username, password, name, emp, qual, taught in [
        ('dlamini', 'zanele.dlamini', 'teacher123', 'Ms. Zanele Dlamini', 'TCH001', 'B.Ed Mathematics', '["Mathematics", "Physical Sciences"]'),
        ('smith', 'john.smith', 'teacher456', 'Mr. John Smith', 'TCH002', 'BA English Literature', '["English", "History"]'),
    ]:
        user = add_user('teacher', username, password, name, f'{username}@school.com')
        teachers[key] = Teacher(user_id=user.id, employee_id=emp, qualification=qual, subjects_taught=taught,
                                hire_date=day - timedelta(days=1500))
        db.session.add(teachers[key])

    subjects = {}
    for name, code, credits in [
        ('Mathematics', 'MATH101', 4), ('Physical Sciences', 'PHY102', 4), ('English', 'ENG101', 3),
        ('Life Sciences', 'BIO101', 3), ('Geography', 'GEO101', 3), ('History', 'HIS101', 3),
        ('Accounting', 'ACC101', 3), ('Business Studies', 'BUS101', 3),
    ]:
        subjects[name] = Subject(name=name, code=code, credits=credits)
        db.session.add(subjects[name])
    db.session.flush()

    taught_by = {'Mathematics': 'dlamini', 'Physical Sciences': 'dlamini', 'English': 'smith', 'History': 'smith'}
    classes = {}
    for name, grade, section, teacher, room in [
        ('Gr 9C', 9, 'C', 'smith', '101'), ('Gr 10A', 10, 'A', 'dlamini', '201'),
        ('Gr 11B', 11, 'B', 'smith', '301'), ('Gr 12A', 12, 'A', 'dlamini', '401'),
    ]:
        cls = classes[name] = Class(name=name, grade=grade, section=section, teacher_id=teachers[teacher].id,
                                    room_number=room, academic_year=year)
        db.session.add(cls)
        db.session.flush()
        for subject, who in taught_by.items():
            db.session.add(ClassSubject(class_id=cls.id, subject_id=subjects[subject].id, teacher_id=teachers[who].id))

    # Timetable: the offset keeps a teacher out of two rooms at once
    names = list(taught_by)
    for c, cls in enumerate(classes.values()):
        for weekday in range(5):
            for period in range(1, 5):
                subject = names[(period - 1 + weekday + [0, 2, 1, 3][c]) % 4]
                if c >= 2:  # only two teachers, so grades 11 and 12 use the later periods
                    slot = period + 4
                else:
                    slot = period
                start = datetime.combine(day, time(8, 0)) + timedelta(minutes=45 * (slot - 1) + (30 if slot > 4 else 0))
                db.session.add(TimetableEntry(
                    class_id=cls.id, subject_id=subjects[subject].id, teacher_id=teachers[taught_by[subject]].id,
                    day_of_week=weekday, period=slot, start_time=start.time(),
                    end_time=(start + timedelta(minutes=45)).time(), room=cls.room_number,
                    academic_year=year, term=term))

    parent_user = add_user('parent', 'parent.ndlovu', 'parent123', 'Mr. Ndlovu', 'parent.ndlovu@email.com', '0829998888')
    parent = Parent(user_id=parent_user.id, occupation='Engineer', relationship='Father')
    db.session.add(parent)
    db.session.flush()

    # name, username, class, usual mark, chance of being present
    people = [
        ('Thabo Ndlovu', 'thabo.ndlovu', 'Gr 10A', 72, .95), ('Sarah Jones', 'sarah.jones', 'Gr 9C', 81, .97),
        ('Lerato Mokoena', 'lerato.mokoena', 'Gr 10A', 64, .90), ('Aiden Naidoo', 'aiden.naidoo', 'Gr 10A', 48, .70),
        ('Ayanda Zulu', 'ayanda.zulu', 'Gr 9C', 57, .88), ('Keabetswe Molefe', 'keabetswe.molefe', 'Gr 11B', 75, .94),
        ('Johan van Wyk', 'johan.vanwyk', 'Gr 11B', 53, .82), ('Priya Pillay', 'priya.pillay', 'Gr 12A', 88, .98),
        ('Sipho Khumalo', 'sipho.khumalo', 'Gr 12A', 61, .91), ('Naledi Sithole', 'naledi.sithole', 'Gr 12A', 69, .93),
    ]
    school_days = [d for d in (day - timedelta(days=n) for n in range(28)) if d.weekday() < 5]
    for i, (name, username, class_name, mark, present) in enumerate(people, 1):
        cls = classes[class_name]
        user = add_user('learner', username, 'learner123', name, f'{username}@student.school.com')
        learner = Learner(user_id=user.id, student_number=f'STU{i:03d}', grade=cls.grade, class_id=cls.id,
                          parent_id=parent.id if name == 'Thabo Ndlovu' else None,
                          date_of_birth=day.replace(year=day.year - cls.grade - 6, day=min(day.day, 28)),
                          enrollment_date=day - timedelta(days=300))
        db.session.add(learner)
        db.session.flush()

        for d in school_days:
            status = 'present' if rng.random() < present else rng.choice(['absent', 'absent', 'late'])
            db.session.add(Attendance(learner_id=learner.id, class_id=cls.id, date=d, status=status, marked_by=admin.id))
        for subject, who in taught_by.items():
            for n, kind in enumerate(['homework', 'test', 'project', 'exam']):
                score = max(20, min(100, round(rng.gauss(mark, 7))))
                db.session.add(Grade(learner_id=learner.id, subject_id=subjects[subject].id, assessment_type=kind,
                                     score=score, max_score=100, term=term, academic_year=year,
                                     date=day - timedelta(days=60 - n * 15), recorded_by=teachers[who].user_id,
                                     grade_letter=grade_letter(score)))
        for n, (fee_type, amount, paid) in enumerate([('Tuition', 5000, rng.choice([0, 2000, 5000]) if i > 1 else 2000),
                                                      ('Library', 500, 500)]):
            paid_on = day - timedelta(days=20 + n)
            fee = Fee(learner_id=learner.id, fee_type=fee_type, amount=amount, paid_amount=paid,
                      status='paid' if paid >= amount else 'partial' if paid else 'pending',
                      due_date=day + timedelta(days=-10 if i % 2 else 20), payment_date=paid_on if paid else None,
                      academic_year=year, term=term)
            db.session.add(fee)
            db.session.flush()
            if paid:
                stamp = datetime.combine(paid_on, time(10, 0))
                db.session.add(PaymentTransaction(
                    transaction_id=f'TXN-DEMO-{fee.id:04d}', fee_id=fee.id, user_id=user.id, amount=paid,
                    payment_method='eft', payment_gateway='manual', status='completed', created_at=stamp,
                    completed_at=stamp))

    for title, subject, who, due in [('Quadratic equations worksheet', 'Mathematics', 'dlamini', 5),
                                     ('Poetry analysis essay', 'English', 'smith', 9)]:
        db.session.add(Assignment(
            title=title, description=f'Complete the {title.lower()} and upload your work.',
            class_id=classes['Gr 10A'].id, subject_id=subjects[subject].id, teacher_id=teachers[who].id,
            due_date=datetime.combine(day + timedelta(days=due), time(16, 0)), max_score=50,
            assignment_type='homework', allow_late_submission=True, late_penalty=10, is_published=True))

    for title, message, kind, role, days in [
        ('School Sports Day', 'Annual Sports Day is coming up. All learners should arrive in sports attire. Parents are welcome to attend.', 'event', 'all', 21),
        ('Parent-Teacher Meeting', 'Parent-teacher meetings run from 14:00 to 17:00.', 'important', 'parent', 14),
        ('Examinations', 'Examinations start soon. Please check the timetable for your schedule.', 'important', 'learner', 28),
    ]:
        when = day + timedelta(days=days)
        db.session.add(Notification(title=title, message=f'{message} Date: {when:%d %B %Y}.', type=kind,
                                    target_role=role, created_by=admin.id, expiry_date=when, created_at=local_now()))
    db.session.commit()
    print('Demo data created.')


def grade_letter(percentage):
    for floor, letter in [(80, 'A'), (70, 'B'), (60, 'C'), (50, 'D'), (40, 'E')]:
        if percentage >= floor:
            return letter
    return 'F'
