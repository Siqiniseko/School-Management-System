from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func

from models import (db, User, Learner, Teacher, Class, Subject, Grade, Attendance, Fee, Assignment,
                    Message, PaymentTransaction, Submission)
from timeutils import local_now, today

PERCENT = Grade.score / Grade.max_score * 100
PRESENT = func.sum(db.case((Attendance.status == 'present', 1), else_=0))


def rate(part, total):
    return round((part or 0) / total * 100, 2) if total else 0


class AnalyticsService:
    def get_overview_stats(self):
        """Get overview statistics"""
        total_learners = Learner.query.count()
        total_teachers = Teacher.query.count()
        since = local_now() - timedelta(days=30)
        return {
            'total_learners': total_learners,
            'total_teachers': total_teachers,
            'total_classes': Class.query.count(),
            'total_subjects': Subject.query.count(),
            'active_users': User.query.filter(User.last_login >= since).count(),
            'learner_teacher_ratio': round(total_learners / total_teachers, 1) if total_teachers else 0
        }

    def get_performance_metrics(self):
        """Calculate academic performance metrics"""
        by_subject = db.session.query(Subject.name, func.avg(PERCENT), func.count(Grade.id)).join(
            Grade, Grade.subject_id == Subject.id).filter(Grade.max_score > 0).group_by(
            Subject.id, Subject.name).order_by(Subject.name).all()

        distribution = {band: 0 for band in ['0-39%', '40-49%', '50-59%', '60-69%', '70-79%', '80-100%']}
        for (value,) in db.session.query(PERCENT).filter(Grade.max_score > 0):
            band = next(b for floor, b in [(80, '80-100%'), (70, '70-79%'), (60, '60-69%'),
                                           (50, '50-59%'), (40, '40-49%'), (float('-inf'), '0-39%')] if value >= floor)
            distribution[band] += 1

        average = func.avg(PERCENT)
        top = db.session.query(Learner, average).join(Grade, Grade.learner_id == Learner.id).filter(
            Grade.max_score > 0).group_by(Learner.id).order_by(average.desc()).limit(10).all()
        return {
            'subject_performance': [{'subject': n, 'avg_score': round(a, 2), 'count': c} for n, a, c in by_subject],
            'grade_distribution': distribution,
            'top_students': [{'name': l.user.full_name, 'avg_score': round(a, 2)} for l, a in top]
        }

    def get_attendance_analytics(self):
        """Analyze attendance patterns"""
        by_day = defaultdict(lambda: [0, 0])  # weekday -> [total, present]
        for day, total, present in db.session.query(
                Attendance.date, func.count(Attendance.id), PRESENT).group_by(Attendance.date):
            by_day[day.weekday()][0] += total
            by_day[day.weekday()][1] += present or 0
        total = sum(t for t, _ in by_day.values())
        present = sum(p for _, p in by_day.values())

        recent = db.session.query(Learner, func.count(Attendance.id), PRESENT).join(
            Attendance, Attendance.learner_id == Learner.id).filter(
            Attendance.date >= today() - timedelta(days=30)).group_by(Learner.id).all()
        return {
            'overall_rate': rate(present, total),
            'by_day': [{'day': d, 'rate': rate(p, t)} for d, (t, p) in sorted(by_day.items())],
            'chronic_absentees': sorted(
                [{'name': l.user.full_name, 'rate': rate(p, t)} for l, t, p in recent if rate(p, t) < 80],
                key=lambda row: row['rate'])
        }

    def learner_attendance_rate(self, learner_id):
        """Attendance percentage for one learner, or None with no records"""
        total, present = db.session.query(func.count(Attendance.id), PRESENT).filter(
            Attendance.learner_id == learner_id).one()
        return rate(present, total) if total else None

    def get_financial_analytics(self):
        """Analyze financial data"""
        expected, collected = db.session.query(func.sum(Fee.amount), func.sum(Fee.paid_amount)).one()

        # From payments received, so part-payments land in the month they were made
        monthly = {m: 0.0 for m in range(1, 13)}
        for amount, when in db.session.query(PaymentTransaction.amount, PaymentTransaction.completed_at).filter(
                PaymentTransaction.status == 'completed'):
            if when and when.year == today().year:
                monthly[when.month] += amount

        owed = func.sum(Fee.amount - Fee.paid_amount)
        outstanding = db.session.query(Learner.grade, owed).join(Fee, Fee.learner_id == Learner.id).filter(
            Fee.status != 'paid').group_by(Learner.grade).order_by(Learner.grade).all()
        by_type = db.session.query(Fee.fee_type, func.sum(Fee.amount)).group_by(Fee.fee_type).all()
        return {
            'collection_rate': rate(collected, expected),
            'total_expected': float(expected or 0),
            'total_collected': float(collected or 0),
            'monthly_trend': monthly,
            'outstanding_by_grade': {str(g): float(a) for g, a in outstanding},
            'fee_type_distribution': {str(t): float(a) for t, a in by_type}
        }

    def get_engagement_metrics(self):
        """Analyze student and teacher engagement"""
        # A class of 30 with 2 assignments should produce 60 submissions
        class_sizes = dict(db.session.query(Learner.class_id, func.count(Learner.id)).group_by(Learner.class_id).all())
        expected = sum(class_sizes.get(class_id, 0) for (class_id,) in
                       db.session.query(Assignment.class_id).filter(Assignment.is_published.is_(True)))
        times = [(s - a).total_seconds() / 86400 for s, a in db.session.query(
            Submission.submitted_at, Assignment.created_at).join(Assignment) if s and a]

        assignments = dict(db.session.query(Assignment.teacher_id, func.count(Assignment.id)).group_by(
            Assignment.teacher_id).all())
        grades = dict(db.session.query(Grade.recorded_by, func.count(Grade.id)).group_by(Grade.recorded_by).all())
        messages = Message.query.count()
        return {
            'assignment_submission_rate': rate(Submission.query.count(), expected),
            'avg_submission_days': round(sum(times) / len(times), 1) if times else 0,
            'teacher_activity': [{'name': t.user.full_name, 'assignments': assignments.get(t.id, 0),
                                  'grades': grades.get(t.user_id, 0)} for t in Teacher.query.all()],
            'message_read_rate': rate(Message.query.filter_by(is_read=True).count(), messages)
        }

    def generate_heatmap_data(self, data_type='attendance'):
        """Attendance by class and date (last 14 days), or marks by grade and subject"""
        if data_type == 'attendance':
            rows = db.session.query(Class.name, Attendance.date, func.count(Attendance.id), PRESENT).join(
                Attendance, Attendance.class_id == Class.id).filter(
                Attendance.date >= today() - timedelta(days=14)).group_by(
                Class.name, Attendance.date).order_by(Attendance.date).all()
            return [{'class': c, 'date': str(d), 'rate': rate(p, t)} for c, d, t, p in rows]
        if data_type == 'grades':
            rows = db.session.query(Learner.grade, Subject.name, func.avg(PERCENT)).select_from(Grade).join(
                Learner, Grade.learner_id == Learner.id).join(Subject, Grade.subject_id == Subject.id).filter(
                Grade.max_score > 0).group_by(Learner.grade, Subject.name).all()
            return [{'grade': g, 'subject': s, 'avg_score': round(a, 2)} for g, s, a in rows]
        return None

    def predict_student_performance(self, learner_id):
        """Per-subject trend: a straight line through the learner's marks, extended by one"""
        by_subject = defaultdict(list)
        for g in Grade.query.filter_by(learner_id=learner_id).order_by(Grade.date, Grade.id):
            if g.max_score and g.subject:
                by_subject[g.subject.name].append(g.percentage)

        predictions = {}
        for name, y in by_subject.items():
            n = len(y)
            if n < 3:
                continue
            mean_x, mean_y = (n - 1) / 2, sum(y) / n
            slope = sum((i - mean_x) * (v - mean_y) for i, v in enumerate(y)) / sum((i - mean_x) ** 2 for i in range(n))
            predictions[name] = {
                'current_avg': round(mean_y, 1),
                'trend': 'improving' if slope > 1 else 'declining' if slope < -1 else 'stable',
                'predicted_next': round(min(100, max(0, mean_y + slope * (n - mean_x))), 1),
                'marks_used': n
            }
        return predictions

    def get_recommendations(self, user):
        """Things the user should act on, each with a page to open"""
        items = []

        def add(kind, priority, message, action, endpoint):
            items.append({'type': kind, 'priority': priority, 'message': message, 'action': action, 'endpoint': endpoint})

        if user.role == 'learner':
            learner = user.learner_profile
            if not learner:
                return items
            attendance = self.learner_attendance_rate(learner.id)
            if attendance is not None and attendance < 85:
                add('attendance', 'high', f'Your attendance is {attendance}%. Aim for 85% or more.',
                    'View my dashboard', 'learner_dashboard')
            missing = Assignment.query.filter(
                Assignment.class_id == learner.class_id, Assignment.is_published.is_(True),
                Assignment.due_date < local_now(),
                ~Assignment.submissions.any(Submission.learner_id == learner.id)).count()
            if missing:
                add('assignments', 'high', f'You have {missing} overdue assignment(s).', 'Open assignments', 'view_assignments')
            average = func.avg(PERCENT)
            for subject, avg in db.session.query(Subject.name, average).join(
                    Grade, Grade.subject_id == Subject.id).filter(
                    Grade.learner_id == learner.id, Grade.max_score > 0).group_by(Subject.name).having(average < 60):
                add('academic', 'medium', f'Your average in {subject} is {avg:.1f}%. Consider asking for extra help.',
                    'Message a teacher', 'view_messages')

        elif user.role == 'teacher' and user.teacher_profile:
            teacher = user.teacher_profile
            ungraded = Submission.query.join(Assignment).filter(
                Assignment.teacher_id == teacher.id, Submission.score.is_(None)).count()
            if ungraded:
                add('grading', 'high', f'You have {ungraded} submission(s) waiting to be graded.',
                    'Grade submissions', 'view_assignments')
            average = func.avg(PERCENT)
            for name, avg in db.session.query(Class.name, average).select_from(Grade).join(
                    Learner, Grade.learner_id == Learner.id).join(Class, Learner.class_id == Class.id).filter(
                    Class.teacher_id == teacher.id, Grade.max_score > 0).group_by(Class.name).having(average < 65):
                add('performance', 'medium', f'Class {name} averages {avg:.1f}%. It may need extra support.',
                    'View marks', 'view_grades')

        elif user.role == 'admin':
            overdue = Fee.query.filter(Fee.due_date < today(), Fee.status != 'paid').count()
            if overdue:
                add('financial', 'high', f'There are {overdue} overdue fee payments.', 'Review fees', 'manage.fees')
            attendance = self.get_attendance_analytics()
            if Attendance.query.count() and attendance['overall_rate'] < 90:
                add('attendance', 'medium', f"Overall attendance is {attendance['overall_rate']}%.",
                    'Open the register', 'manage.attendance')
        return items
