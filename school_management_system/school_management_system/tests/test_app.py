import io
import re
from datetime import timedelta

import pytest

from app import app
from models import (Assignment, Attendance, Class, Fee, Grade, Learner, Message, Notification, ParentTeacherMessage,
                    PaymentTransaction, Subject, Submission, Teacher, User, VirtualClass, db)
from timeutils import local_now, today

ROLES = ['admin', 'teacher', 'learner', 'parent', 'accountant']


def person(username):
    return User.query.filter_by(username=username).one()


def text(response):
    return response.get_data(as_text=True)


# Every page

@pytest.mark.parametrize('role', ROLES)
def test_every_link_works(login, role):
    client, seen, queue = login(role), set(), ['/dashboard']
    while queue:
        url = queue.pop()
        if url in seen or url == '/logout' or url.startswith('//') or '${' in url:
            continue
        seen.add(url)
        response = client.get(url)
        assert response.status_code in (200, 302), f'{role}: {url} -> {response.status_code}'
        if response.status_code == 302:
            assert '/login' not in response.location, url
            queue.append(response.location)
        elif response.mimetype == 'text/html':
            queue += [u.replace('&amp;', '&') for u in re.findall(r'href="(/[^"#]*)"', text(response))]
    assert len(seen) > 8


def test_no_dead_links():
    import glob
    for path in glob.glob(app.root_path + '/templates/*.html'):
        with open(path) as f:
            assert not re.search(r'<a\b[^>]*href="#"', f.read()), path


def test_public_pages():
    client = app.test_client()
    assert client.get('/').status_code == 200
    assert client.get('/login').status_code == 200
    assert client.get('/dashboard').status_code == 302
    assert client.get('/nope').status_code == 404


# Sign in

def test_login_and_open_redirect(login):
    client = app.test_client()
    assert 'Invalid username' in text(client.post('/login', data={'username': 'admin', 'password': 'wrong'}))
    for bad in ('https://evil.example', '//evil.example', '/\\evil.example'):
        response = app.test_client().post('/login', query_string={'next': bad}, data={'role': 'admin'})
        assert response.location == '/dashboard'
    response = app.test_client().post('/login', query_string={'next': '/reports'}, data={'role': 'admin'})
    assert response.location == '/reports'


def test_demo_login_needs_demo_mode(login):
    app.config['DEMO_MODE'] = False
    try:
        client = app.test_client()
        assert 'Quick Demo Access' not in text(client.get('/login'))
        assert client.post('/login', data={'role': 'admin'}).status_code == 200
    finally:
        app.config['DEMO_MODE'] = True


def test_csrf_is_enforced():
    app.config['WTF_CSRF_ENABLED'] = True
    client = app.test_client()
    client.post('/login', data={'role': 'admin'})
    assert client.get('/dashboard').location.endswith('/login?next=%2Fdashboard')
    token = re.search(r'name="csrf_token" value="([^"]+)"', text(client.get('/login'))).group(1)
    assert client.post('/login', data={'role': 'admin', 'csrf_token': token}).location == '/dashboard'


# Teaching workflow

def submit(client, assignment_id, content, name='work.txt'):
    return client.post(f'/assignments/{assignment_id}/submit', data={'files': (io.BytesIO(content), name)},
                       follow_redirects=True)


def test_assignment_from_creation_to_mark(login, ctx):
    teacher, thabo = login('teacher'), login('learner')
    lerato = login(username='lerato.mokoena', password='learner123')
    cls, maths = Class.query.filter_by(name='Gr 10A').one(), Subject.query.filter_by(name='Mathematics').one()
    response = teacher.post('/assignments/create', data={
        'title': 'Algebra', 'description': 'Do it', 'class_id': cls.id, 'subject_id': maths.id, 'max_score': 50,
        'due_date': (local_now() + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'), 'publish': 'on',
        'attachments': (io.BytesIO(b'questions'), 'q.txt')}, follow_redirects=True)
    assert 'created successfully' in text(response)
    a = Assignment.query.filter_by(title='Algebra').one()

    essay = b'The quadratic formula gives both roots of any equation of the second degree in one variable.'
    assert 'type not allowed' in text(submit(thabo, a.id, b'x', 'virus.exe'))
    assert Submission.query.filter_by(assignment_id=a.id).count() == 0
    assert 'submitted successfully' in text(submit(thabo, a.id, essay))
    assert 'already submitted' in text(submit(thabo, a.id, essay))
    submit(lerato, a.id, essay)

    first, second = Submission.query.filter_by(assignment_id=a.id).order_by(Submission.id).all()
    report = teacher.post(f'/api/plagiarism/check/{second.id}').json['report']
    assert report['overall_similarity'] > 99 and report['matches']['internal'][0]['submission_id'] == first.id

    url = re.search(rf'/uploads/submissions/{first.id}/[^"]+', text(teacher.get(f'/assignments/{a.id}/submissions'))).group()
    assert teacher.get(url).data == essay and thabo.get(url).status_code == 200
    assert lerato.get(url).status_code == 404 and login('accountant').get(url).status_code == 404

    grade_url = f'/assignments/{a.id}/grade'
    assert teacher.post(grade_url, json={'learner_id': first.learner_id, 'score': 51}).status_code == 400
    assert teacher.post(grade_url, json={'learner_id': first.learner_id, 'score': 0}).json['success']
    assert '0/50' in text(thabo.get('/assignments'))
    assert teacher.post(grade_url, json={'learner_id': first.learner_id, 'score': 40}).json['success']
    grades = Grade.query.filter_by(submission_id=first.id).all()
    assert [(g.score, g.grade_letter, bool(g.term)) for g in grades] == [(40, 'A', True)]
    assert lerato.post(grade_url, json={'learner_id': second.learner_id, 'score': 50}).status_code == 403


def test_late_rules(login, ctx):
    teacher, learner = login('teacher'), login('learner')
    a = Assignment.query.filter_by(title='Quadratic equations worksheet').one()
    a.due_date, a.allow_late_submission = local_now() - timedelta(minutes=5), False
    db.session.commit()
    assert 'not accepted' in text(submit(learner, a.id, b'work'))
    a.allow_late_submission = True
    db.session.commit()
    submit(learner, a.id, b'work')
    s = Submission.query.filter_by(assignment_id=a.id).one()
    assert s.is_late
    teacher.post(f'/assignments/{a.id}/grade', json={'learner_id': s.learner_id, 'score': 50})
    db.session.refresh(s)
    assert s.score == 45  # 10% penalty


def test_register_and_marks(login, ctx):
    teacher = login('teacher')
    cls = Class.query.filter_by(name='Gr 10A').one()
    members = cls.learners.all()
    thabo = person('thabo.ndlovu').learner_profile
    data = {'class_id': cls.id, 'date': today(), **{f'status_{m.id}': 'present' for m in members}}
    data[f'status_{thabo.id}'] = 'absent'
    for _ in range(2):  # saving twice must update, not duplicate
        assert 'Register saved' in text(teacher.post('/manage/attendance', data=data, follow_redirects=True))
    assert Attendance.query.filter_by(date=today(), class_id=cls.id).count() == len(members)
    assert Notification.query.filter_by(title='Attendance alert').count() <= 1
    data['date'] = today() + timedelta(days=1)
    assert 'future date' in text(teacher.post('/manage/attendance', data=data, follow_redirects=True,
                                              headers={'Referer': 'http://localhost/manage/attendance'}))

    before = Grade.query.count()
    marks = {'class_id': cls.id, 'subject_id': Subject.query.filter_by(name='Mathematics').one().id, 'date': today(),
             'assessment_type': 'test', 'max_score': 40, f'score_{thabo.id}': 30}
    assert '1 mark(s) saved' in text(teacher.post('/manage/marks', data=marks, follow_redirects=True))
    assert Grade.query.count() == before + 1
    english = {**marks, 'subject_id': Subject.query.filter_by(name='Accounting').one().id}
    teacher.post('/manage/marks', data=english)
    assert Grade.query.count() == before + 1


def test_timetable_blocks_double_booking(login, ctx):
    admin = login('admin')
    e = admin.get('/api/timetable').json[0]
    clash = {**e, 'start_time': e['start_time'], 'end_time': e['end_time']}
    clash.pop('id')
    response = admin.post('/api/timetable', json=clash)
    assert response.status_code == 400 and 'already has' in response.json['error']
    clash.update(start_time='15:00', end_time='15:45', period=9)
    created = admin.post('/api/timetable', json=clash).json['id']
    assert admin.put('/api/timetable', json={**clash, 'id': created, 'room': '9'}).json['success']
    assert login('teacher').delete(f'/api/timetable?id={created}').status_code == 403
    assert admin.delete(f'/api/timetable?id={created}').json['success']


# Money

def test_eft_is_credited_once(login, ctx):
    parent, office = login('parent'), login('accountant')
    fee = Fee.query.filter_by(learner_id=person('thabo.ndlovu').learner_profile.id, fee_type='Tuition').one()
    owed = fee.outstanding
    for amount in ('-5', '0', 'nan', 'abc', str(owed + 1)):
        parent.post('/payment/eft', data={'fee_id': fee.id, 'amount': amount, 'reference': 'x'})
    assert PaymentTransaction.query.filter_by(status='pending').count() == 0
    parent.post('/payment/eft', data={'fee_id': fee.id, 'amount': '1000', 'reference': 'THABO',
                                      'proof': (io.BytesIO(b'%PDF-1.4'), 'p.pdf')})
    t = PaymentTransaction.query.filter_by(status='pending').one()
    db.session.refresh(fee)
    assert fee.outstanding == owed
    assert parent.get(f'/payment/{t.id}/receipt').status_code == 404
    for _ in range(2):
        office.post(f'/manage/payments/{t.id}/review', data={'decision': 'approve'})
    db.session.refresh(fee)
    assert fee.outstanding == owed - 1000
    assert parent.get(f'/payment/{t.id}/receipt').data.startswith(b'%PDF')
    office.post(f'/manage/fees/{fee.id}/pay', data={'amount': fee.outstanding, 'method': 'cash'})
    db.session.refresh(fee)
    assert (fee.status, fee.outstanding) == ('paid', 0)


def test_stripe_flow_with_a_fake_gateway(login, ctx, monkeypatch):
    from types import SimpleNamespace as NS

    from app import payment_service
    intent = NS(id='pi_1', client_secret='s', status='succeeded')
    fake = NS(PaymentIntent=NS(create=lambda **k: calls.append(k) or intent, retrieve=lambda i: intent))
    calls = []
    monkeypatch.setattr(payment_service, '_stripe', lambda: fake)
    monkeypatch.setattr(payment_service, 'available_gateways', lambda: ['stripe'])
    admin, parent = login('admin'), login('parent')
    learner = person('thabo.ndlovu').learner_profile
    admin.post('/manage/fees/create', data={'target': f'learner:{learner.id}', 'fee_type': 'Trip', 'amount': '19.99',
                                            'due_date': today()})
    fee = Fee.query.filter_by(fee_type='Trip').one()
    assert parent.post('/payment/create', json={'fee_id': fee.id, 'amount': '19.99'}).json['success']
    assert calls[0]['amount'] == 1999
    for _ in range(2):
        assert parent.post('/payment/confirm/pi_1').json['success']
    db.session.refresh(fee)
    assert (fee.paid_amount, fee.status) == (19.99, 'paid')


def test_unconfigured_services_say_so(login, ctx):
    fee = Fee.query.filter(Fee.learner_id == person('thabo.ndlovu').learner_profile.id).first()
    response = login('parent').post('/payment/create', json={'fee_id': fee.id, 'amount': 1})
    assert response.status_code == 400
    response = login('admin').post('/api/sms/send', json={'phone': '0821234567', 'message': 'hi'})
    assert response.json['error'] == 'No SMS service configured'
    assert app.test_client().post('/payment/webhook/stripe', data=b'{}').status_code == 400


# Privacy between users

def test_people_only_see_their_own(login, ctx):
    thabo, sarah = person('thabo.ndlovu').learner_profile, person('sarah.jones').learner_profile
    parent, learner, teacher = login('parent'), login('learner'), login('teacher')
    smith = login(username='john.smith', password='teacher456')
    for client, own, other in [(parent, thabo.id, sarah.id), (learner, thabo.id, sarah.id)]:
        assert client.get(f'/reports/generate/academic/{own}').data.startswith(b'%PDF')
        assert client.get(f'/reports/generate/academic/{other}').status_code == 404
    assert parent.get(f'/manage/learners/{sarah.id}').status_code == 404
    assert parent.get(f'/api/analytics/predict/{sarah.id}').status_code == 404
    fee = Fee.query.filter_by(learner_id=sarah.id).first()
    assert parent.post('/payment/eft', data={'fee_id': fee.id, 'amount': 1, 'reference': 'x'}).status_code == 404
    for url in ('/api/fees/summary', '/api/analytics/financial', '/api/analytics/heatmap/attendance'):
        assert learner.get(url).status_code == 403, url
    assert teacher.get('/api/analytics/financial').status_code == 403
    a = Assignment.query.filter_by(title='Quadratic equations worksheet').one()
    assert smith.get(f'/assignments/{a.id}/submissions').status_code == 404
    for path in ('../secret_key', '..%2fsecret_key', 'submissions/../../secret_key'):
        assert learner.get('/uploads/' + path).status_code == 404
    for url in ('/manage/users', '/manage/fees', '/manage/classes'):
        assert learner.get(url).status_code == 302


def test_upload_stays_in_own_folder(login):
    client = login('learner')
    response = client.post('/api/upload', data={'subfolder': '../../..', 'file': (io.BytesIO(b'a'), 'a.txt')})
    assert response.json['url'].startswith('/uploads/users/') and 'path' not in response.json
    assert client.get(response.json['url']).data == b'a'
    assert login('parent').get(response.json['url']).status_code == 404


def test_messages_and_meetings(login, ctx):
    parent, teacher = login('parent'), login('teacher')
    dlamini, thabo = person('zanele.dlamini'), person('thabo.ndlovu')
    parent.post('/messages/send', data={'receiver_id': dlamini.id, 'subject': 'Hi <b>', 'content': 'Hello',
                                        'attachment': (io.BytesIO(b'note'), 'n.txt')})
    m = Message.query.one()
    assert 'Hi &lt;b&gt;' in text(teacher.get('/messages'))
    assert teacher.get(f'/uploads/messages/{m.attachment}').data == b'note'
    assert login('learner').get(f'/uploads/messages/{m.attachment}').status_code == 404
    parent.post('/messages/send', data={'receiver_id': thabo.id, 'subject': 'x', 'content': 'x'})
    assert Message.query.count() == 1
    parent.post('/parent-teacher/meeting', data={'teacher_id': dlamini.teacher_profile.id, 'message': 'Progress',
                                                 'learner_id': thabo.learner_profile.id})
    meeting = ParentTeacherMessage.query.one()
    parent.post(f'/parent-teacher/meeting/{meeting.id}', data={'status': 'confirmed'})
    db.session.refresh(meeting)
    assert meeting.meeting_status == 'requested'
    teacher.post(f'/parent-teacher/meeting/{meeting.id}', data={'status': 'confirmed'})
    db.session.refresh(meeting)
    assert meeting.meeting_status == 'confirmed'


def test_notifications_are_read_per_user(login):
    parent, learner = login('parent'), login('learner')
    login('admin').post('/manage/notices', data={'title': 'Fresh', 'message': 'm', 'target_role': 'all', 'type': 'event'})
    data = parent.get('/api/notifications/recent').json
    sports = next(n for n in data['items'] if n['title'] == 'Fresh')
    assert parent.post(f"/api/notifications/{sports['id']}/read").json['success']
    assert sports['id'] not in [n['id'] for n in parent.get('/api/notifications/recent').json['items']]
    assert sports['id'] in [n['id'] for n in learner.get('/api/notifications/recent').json['items']]


# Administration, reports, analytics, virtual classes

def test_admin_adds_people_and_classes(login, ctx):
    admin = login('admin')
    dlamini = Teacher.query.first()
    admin.post('/manage/classes', data={'name': 'Gr 8Z', 'grade': 8, 'teacher_id': dlamini.id})
    cls = Class.query.filter_by(name='Gr 8Z').one()
    base = {'role': 'learner', 'full_name': 'New Kid', 'email': 'new@x.co.za', 'password': 'longenough',
            'student_number': 'S900', 'class_id': cls.id}
    admin.post('/manage/users/new', data={**base, 'username': 'admin'})
    assert User.query.filter_by(full_name='New Kid').count() == 0
    admin.post('/manage/users/new', data={**base, 'username': 'new.kid'})
    user = person('new.kid')
    assert user.learner_profile.grade == 8
    client = login(username='new.kid', password='longenough')
    assert client.get('/learner/dashboard').status_code == 200
    assert client.get(f'/reports/generate/academic/{user.learner_profile.id}').data.startswith(b'%PDF')
    assert 'cannot be deleted' in text(admin.post(f'/manage/classes/{cls.id}/delete', follow_redirects=True,
                                                 headers={'Referer': 'http://localhost/manage/classes'}))
    admin.post(f'/manage/users/{user.id}/toggle')
    assert client.get('/learner/dashboard').status_code == 302
    me = person('admin')
    admin.post(f'/manage/users/{me.id}/toggle')
    db.session.refresh(me)
    assert me.is_active


def test_reports(login, ctx):
    admin, cls = login('admin'), Class.query.filter_by(name='Gr 10A').one()
    for url in (f'/reports/generate/class/{cls.id}', f'/reports/generate/attendance/{cls.id}?month=12',
                '/reports/generate/financial', '/reports/generate/financial?start_date=2026-01-01&end_date=2026-12-31'):
        assert admin.get(url).data.startswith(b'%PDF'), url
    assert admin.get('/reports/generate/financial?start_date=junk').status_code == 302


def test_analytics(login, ctx):
    admin, teacher = login('admin'), login('teacher')
    for section in ('overview', 'performance', 'attendance', 'financial', 'engagement', 'recommendations', 'insights'):
        assert admin.get(f'/api/analytics/{section}').status_code == 200, section
    assert 0 <= admin.get('/api/analytics/engagement').json['assignment_submission_rate'] <= 100
    aiden, cls = person('aiden.naidoo').learner_profile, Class.query.filter_by(name='Gr 10A').one()
    assert teacher.get(f'/api/analytics/predict/dropout/{aiden.id}').json['prediction']['risk_level'] in ('Medium', 'High')
    assert 0 <= teacher.get(f'/api/analytics/predict/performance/{aiden.id}').json['prediction']['predicted_score'] <= 100
    assert len(teacher.get(f'/api/analytics/predict/class/{cls.id}').json['predictions']) == cls.learners.count()
    assert 'needed' in admin.post('/api/analytics/train').json['message']
    assert 'Overview' in text(admin.get('/api/analytics/export'))


def test_model_trains_with_enough_learners(ctx):
    import random
    from predictive_analytics import PredictiveAnalytics
    rng, subject = random.Random(1), Subject.query.first()
    for i in range(40):
        u = User(username=f'm{i}', email=f'm{i}@x', role='learner', full_name=f'M{i}', password_hash='x')
        db.session.add(u)
        db.session.flush()
        l = Learner(user_id=u.id, student_number=f'M{i}', grade=9)
        db.session.add(l)
        db.session.flush()
        level = rng.uniform(30, 90)
        for d in range(5):
            db.session.add(Grade(learner_id=l.id, subject_id=subject.id, score=level + rng.gauss(0, 4), max_score=100,
                                 date=today() - timedelta(days=9 - d)))
    db.session.flush()
    service = PredictiveAnalytics()
    success, message = service.train_performance_model()
    assert success and service.accuracy > .7, message
    result, _ = service.predict_performance(l.id, save=False)
    assert result['method'] == 'model' and abs(result['predicted_score'] - level) < 15
    db.session.rollback()


def test_virtual_class(login, ctx):
    teacher, learner = login('teacher'), login('learner')
    cls = Class.query.filter_by(name='Gr 10A').one()
    data = {'title': 'Live maths', 'class_id': cls.id, 'duration': 30, 'platform': 'link',
            'start_time': (local_now() + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M')}
    teacher.post('/virtual-class/create', data={**data, 'meeting_url': 'javascript:alert(1)'})
    assert VirtualClass.query.count() == 0
    teacher.post('/virtual-class/create', data={**data, 'meeting_url': 'https://meet.example/abc'})
    teacher.post('/virtual-class/create', data={**data, 'title': 'Second', 'platform': 'jitsi'})
    lesson = VirtualClass.query.filter_by(title='Live maths').one()
    lesson.start_time = local_now() - timedelta(minutes=5)  # in progress must still be joinable
    db.session.commit()
    assert 'Live maths' in text(learner.get('/virtual-class')) and 'Join now' in text(learner.get('/virtual-class'))
    assert learner.post(f'/virtual-class/join/{lesson.id}').location == 'https://meet.example/abc'
    assert lesson.attendees.count() == 1
    outsider = login(username='sarah.jones', password='learner123')
    assert outsider.post(f'/virtual-class/join/{lesson.id}').status_code == 404


def test_profile(login, ctx):
    from PIL import Image
    client = login(username='priya.pillay', password='learner123')
    image = io.BytesIO()
    Image.new('LA', (900, 600)).save(image, 'PNG')
    image.seek(0)
    assert client.post('/api/upload/profile', data={'file': (image, 'me.png')}).json['success']
    assert client.post('/api/upload/profile', data={'file': (io.BytesIO(b'no'), 'x.png')}).status_code == 400
    client.post('/profile', data={'action': 'password', 'current_password': 'wrong', 'new_password': 'a' * 9, 'confirm_password': 'a' * 9})
    assert person('priya.pillay').check_password('learner123')
    client.post('/profile', data={'action': 'password', 'current_password': 'learner123', 'new_password': 'a' * 9, 'confirm_password': 'a' * 9})
    login(username='priya.pillay', password='a' * 9)


def test_email_templates_render(ctx):
    from flask import render_template
    learner = person('thabo.ndlovu').learner_profile
    grade, assignment = learner.grades.first(), Assignment.query.first()
    with app.test_request_context():
        for name, values in {
            'welcome': {'user': learner.user}, 'new_assignment': {'learner': learner, 'assignment': assignment},
            'new_grade': {'learner': learner, 'grade': grade},
            'parent_grade_notification': {'parent': learner.parent, 'learner': learner, 'grade': grade},
            'attendance_alert': {'parent': learner.parent, 'learner': learner, 'summary': {'status': 'absent', 'date': 'today'}},
            'notification': {'user': learner.user, 'notification': Notification.query.first()},
            'new_message': {'receiver': learner.user, 'sender': learner.user, 'message': Message(subject='s', content='c')},
            'virtual_class_notification': {'learner': learner, 'teacher': Teacher.query.first(),
                                           'virtual_class': VirtualClass(title='t', duration=5, start_time=local_now())},
        }.items():
            assert '</html>' in render_template(f'email/{name}.html', **values)


# Mobile API

@pytest.mark.parametrize('username,password', [
    ('thabo.ndlovu', 'learner123'), ('zanele.dlamini', 'teacher123'), ('parent.ndlovu', 'parent123'),
    ('admin', 'admin123'), ('finance.officer', 'account123')])
def test_mobile_api(username, password):
    app.config['WTF_CSRF_ENABLED'] = True  # the mobile API must work without a CSRF token
    client = app.test_client()
    assert client.post('/api/mobile/auth/login', json={'username': username, 'password': 'no'}).status_code == 401
    assert client.get('/api/mobile/dashboard').status_code == 401
    tokens = client.post('/api/mobile/auth/login', json={'username': username, 'password': password, 'device_token': 'd'}).json
    headers = {'Authorization': f"Bearer {tokens['access_token']}"}
    for path in ('dashboard', 'assignments', 'attendance', 'grades', 'messages', 'timetable', 'virtual-classes'):
        status = client.get(f'/api/mobile/{path}', headers=headers).status_code
        assert status == (403 if (username, path) == ('finance.officer', 'grades') else 200), path
    assert client.get('/api/mobile/grades/999999', headers=headers).status_code in (403, 404)
    assert client.post('/api/mobile/messages', headers=headers, json={}).status_code == 400
    refreshed = client.post('/api/mobile/auth/refresh', headers={'Authorization': f"Bearer {tokens['refresh_token']}"})
    assert refreshed.status_code == 200 and refreshed.json['access_token']
    if username in ('thabo.ndlovu', 'parent.ndlovu'):
        assert client.get('/api/mobile/payments', headers=headers).json['fees']
    if username == 'thabo.ndlovu':
        a = client.get('/api/mobile/assignments', headers=headers).json['assignments']
        essay = next(x for x in a if x['title'] == 'Poetry analysis essay')
        response = client.post(f"/api/mobile/assignments/{essay['id']}/submit", headers=headers,
                               data={'files': (io.BytesIO(b'poem'), 'p.txt')})
        assert response.status_code == 201, response.text
