"""Early-warning estimates for staff.

Performance: with enough history a regression model learns each learner's latest
mark from the marks before it, and is scored by cross-validation. Until then, or
if the model is no better than a simple average, the learner's own trend is used.

Dropout risk: the school has no record of real dropouts to learn from, so this is
an openly rule-based score rather than a model trained on its own rules.
"""
import json
import statistics
from datetime import timedelta

from models import db, Attendance, Class, Grade, Learner, StudentPrediction
from timeutils import local_now, today

FEATURES = ['avg_grade', 'std_grade', 'min_grade', 'max_grade', 'grade_trend', 'grade_level']
MIN_TRAINING_LEARNERS = 30


class PredictiveAnalytics:
    def __init__(self):
        self.model = None
        self.accuracy = None
        self.last_trained = None
        self.tried_training = False

    @staticmethod
    def marks(learner_id):
        return [g.percentage for g in Grade.query.filter_by(learner_id=learner_id).order_by(Grade.date, Grade.id)
                if g.max_score]

    @staticmethod
    def grade_features(marks, grade_level):
        recent, older = marks[-3:], marks[:-3]
        return {
            'avg_grade': statistics.fmean(marks),
            'std_grade': statistics.pstdev(marks),
            'min_grade': min(marks),
            'max_grade': max(marks),
            'grade_trend': statistics.fmean(recent) - statistics.fmean(older) if older else 0,
            'grade_level': grade_level or 0
        }

    def prepare_learner_features(self, learner_id):
        learner = db.session.get(Learner, learner_id)
        if not learner:
            return None
        marks = self.marks(learner_id)
        features = self.grade_features(marks, learner.grade) if marks else {}

        records = Attendance.query.filter_by(learner_id=learner_id).all()
        if records:
            def share(status, rows):
                return sum(r.status == status for r in rows) / len(rows) * 100
            recent = [r for r in records if r.date >= today() - timedelta(days=30)]
            features.update(attendance_rate=share('present', records), late_rate=share('late', records),
                            recent_attendance=share('present', recent or records))
        features['marks_count'] = len(marks)
        return features

    def train_performance_model(self):
        """Learn a learner's latest mark from the marks before it"""
        self.tried_training = True
        X, y = [], []
        for learner in Learner.query.all():
            marks = self.marks(learner.id)
            if len(marks) >= 4:
                features = self.grade_features(marks[:-1], learner.grade)
                X.append([features[name] for name in FEATURES])
                y.append(marks[-1])
        if len(X) < MIN_TRAINING_LEARNERS:
            return False, (f'{len(X)} learners have enough marks; {MIN_TRAINING_LEARNERS} are needed. '
                           "Predictions use each learner's own trend until then.")

        from sklearn.linear_model import Ridge
        from sklearn.model_selection import cross_val_score
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        model = make_pipeline(StandardScaler(), Ridge())
        score = float(cross_val_score(model, X, y, cv=5, scoring='r2').mean())
        if score <= 0:
            self.model = None
            return False, f'The model did not beat a simple average (R² {score:.2f}), so trends are used instead.'
        self.model = model.fit(X, y)
        self.accuracy, self.last_trained = score, local_now()
        return True, f'Trained on {len(X)} learners. Cross-validated R²: {score:.2f}'

    def _performance(self, features):
        """(prediction, method) or None"""
        if not features or features['marks_count'] < 3:
            return None
        if not self.tried_training:  # models live in memory, so retrain once after a restart
            self.train_performance_model()
        if self.model is not None:
            value, method = float(self.model.predict([[features[n] for n in FEATURES]])[0]), 'model'
        else:
            value, method = features['avg_grade'] + features['grade_trend'] / 2, 'trend'
        return min(100.0, max(0.0, value)), method

    def predict_performance(self, learner_id, save=True):
        features = self.prepare_learner_features(learner_id)
        result = self._performance(features)
        if result is None:
            return None, 'At least 3 marks are needed for a prediction'
        prediction, method = result
        # How steady the marks are, scaled down when there are few. Not a probability.
        confidence = max(10.0, 100 - 2 * features['std_grade']) * min(1, features['marks_count'] / 6)
        factors = self.get_influential_factors(features)
        if save:
            self._save(learner_id, 'performance', prediction, confidence, factors, method)
        return {'predicted_score': round(prediction, 1), 'confidence': round(confidence, 1),
                'method': method, 'factors': factors}, None

    def predict_dropout_risk(self, learner_id, save=True):
        features = self.prepare_learner_features(learner_id)
        if not features or ('attendance_rate' not in features and not features['marks_count']):
            return None, 'No marks or attendance recorded yet'
        score, factors = 0, []

        def check(name, label, limits, worse_below=True):
            nonlocal score
            value = features.get(name)
            if value is None:
                return
            for limit, points in limits:
                if (value < limit) if worse_below else (value > limit):
                    score += points
                    factors.append({'factor': label, 'value': f'{value:.1f}%', 'threshold': f'{limit}%'})
                    return

        check('recent_attendance', 'Low attendance in the last 30 days', [(75, 45), (85, 25)])
        check('avg_grade', 'Low average mark', [(40, 35), (50, 25)])
        check('grade_trend', 'Falling marks', [(-10, 20), (-5, 10)])
        check('late_rate', 'Often late', [(20, 10)], worse_below=False)
        level = 'High' if score >= 60 else 'Medium' if score >= 25 else 'Low'
        if save:
            self._save(learner_id, 'dropout_risk', score, None, factors, 'rules')
        return {'risk_level': level, 'risk_score': score, 'method': 'rules', 'factors': factors,
                'recommendations': self.get_intervention_recommendations(level)}, None

    @staticmethod
    def _save(learner_id, kind, value, confidence, factors, version):
        db.session.add(StudentPrediction(learner_id=learner_id, prediction_type=kind, predicted_value=value,
                                         confidence=confidence, factors=json.dumps(factors), model_version=version))
        db.session.commit()

    @staticmethod
    def get_influential_factors(features):
        factors = []

        def add(label, impact, value, advice):
            factors.append({'factor': label, 'impact': impact, 'current_value': round(value, 1), 'recommendation': advice})

        if features.get('attendance_rate', 100) < 85:
            add('Low attendance', 'negative', features['attendance_rate'], 'Improve attendance to boost performance')
        if features['grade_trend'] < -5:
            add('Declining grades', 'negative', features['grade_trend'], 'Seek additional academic support')
        if features['avg_grade'] > 80:
            add('Strong academic performance', 'positive', features['avg_grade'], 'Continue excellent work')
        return factors

    @staticmethod
    def get_intervention_recommendations(level):
        return {
            'High': ['Schedule a parent-teacher meeting', 'Assign an academic mentor or tutor',
                     'Monitor attendance daily', 'Consider a counselling referral'],
            'Medium': ['Monitor attendance weekly', 'Give extra support in weak subjects',
                       'Send parents a progress report every two weeks'],
            'Low': ['Continue regular monitoring']
        }[level]

    def generate_class_predictions(self, class_id):
        class_obj = db.session.get(Class, class_id)
        if not class_obj:
            return None
        rows = []
        for learner in class_obj.learners:
            performance, _ = self.predict_performance(learner.id, save=False)
            risk, _ = self.predict_dropout_risk(learner.id, save=False)
            rows.append({
                'learner_id': learner.id,
                'name': learner.user.full_name,
                'predicted_score': performance['predicted_score'] if performance else None,
                'risk_level': risk['risk_level'] if risk else None,
                'risk_score': risk['risk_score'] if risk else None,
                'factors': [f['factor'] for f in risk['factors']] if risk else []
            })
        return sorted(rows, key=lambda r: -(r['risk_score'] or 0))

    def get_analytics_insights(self):
        insights, predicted, high_risk = [], [], []
        for learner in Learner.query.all():
            performance, _ = self.predict_performance(learner.id, save=False)
            risk, _ = self.predict_dropout_risk(learner.id, save=False)
            if performance:
                predicted.append(performance['predicted_score'])
            if risk and risk['risk_level'] == 'High':
                high_risk.append(learner.user.full_name)
        if high_risk:
            insights.append({'type': 'risk', 'severity': 'high', 'message': f'{len(high_risk)} learner(s) at high risk: {", ".join(high_risk[:5])}.',
                             'action': 'Arrange support'})
        if predicted and statistics.fmean(predicted) < 65:
            insights.append({'type': 'academic', 'severity': 'medium',
                             'message': f'The school-wide predicted average is {statistics.fmean(predicted):.1f}%.',
                             'action': 'Review teaching strategies'})
        records = Attendance.query.filter(Attendance.date >= today() - timedelta(days=30)).all()
        if records:
            present = sum(r.status == 'present' for r in records) / len(records) * 100
            if present < 85:
                insights.append({'type': 'attendance', 'severity': 'medium',
                                 'message': f'Attendance averaged {present:.1f}% over the last 30 days.',
                                 'action': 'Follow up on absences'})
        return insights
