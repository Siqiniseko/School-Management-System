import json
import os
import re
import statistics

from models import db, PlagiarismCheck, Submission
from timeutils import local_now


def sent_tokenize(text):
    return [s.strip() for s in re.split(r'(?<=[.!?])\s+', text) if s.strip()]


class PlagiarismDetector:
    """Compares a submission with the other submissions for the same assignment (TF-IDF).

    There is no web search behind this. The writing-style score only counts
    stock phrases and patterns: it is a prompt to look closer, never proof.
    """
    
    def __init__(self, upload_folder='uploads'):
        self.upload_folder = upload_folder
        
        # AI detection keywords
        self.ai_indicators = [
            'as an ai', 'i cannot', 'i don\'t have', 'as a language model',
            'it is important to note', 'however, it is crucial',
            'in conclusion', 'firstly', 'secondly', 'thirdly', 'lastly',
            'it is worth mentioning', 'one could argue'
        ]
    
    def extract_text_from_file(self, filepath):
        """Extract text from various file formats"""
        text = ""
        
        try:
            if filepath.endswith('.pdf'):
                from pypdf import PdfReader
                with open(filepath, 'rb') as file:
                    pdf_reader = PdfReader(file)
                    for page in pdf_reader.pages:
                        text += (page.extract_text() or '') + '\n'
            
            elif filepath.endswith('.docx'):
                import docx
                doc = docx.Document(filepath)
                for para in doc.paragraphs:
                    text += para.text + "\n"
            
            elif filepath.endswith(('.txt', '.csv', '.py', '.java', '.cpp')):
                with open(filepath, 'r', encoding='utf-8', errors='ignore') as file:
                    text = file.read()
        
        except Exception as e:
            print(f"Error extracting text: {e}")
        
        return self.clean_text(text)
    
    def submission_text(self, submission):
        """All readable text in a submission's files"""
        folder = os.path.join(self.upload_folder, 'submissions', str(submission.id))
        files = json.loads(submission.files) if submission.files else []
        return ' '.join(self.extract_text_from_file(os.path.join(folder, f)) for f in files).strip()
    
    def clean_text(self, text):
        """Clean and preprocess text"""
        # Remove extra whitespace
        text = re.sub(r'\s+', ' ', text)
        # Remove special characters but keep punctuation
        text = re.sub(r'[^\w\s\.\,\!\?\-\']', '', text)
        return text.strip()
    
    def check_internal_plagiarism(self, submission_text, submission):
        """Check plagiarism against other submissions for the same assignment"""
        others = Submission.query.filter(
            Submission.assignment_id == submission.assignment_id,
            Submission.id != submission.id,
            Submission.files.isnot(None)
        ).all()
        
        corpus = [(sub, text) for sub in others for text in [self.submission_text(sub)] if text]
        if not corpus:
            return {'similarity_score': 0, 'matches': [], 'compared_with': 0}
        
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics.pairwise import cosine_similarity
        try:
            matrix = TfidfVectorizer(max_features=5000, ngram_range=(1, 3)).fit_transform(
                [text for _, text in corpus] + [submission_text])
        except ValueError:  # nothing but punctuation
            return {'similarity_score': 0, 'matches': [], 'compared_with': len(corpus)}
        scores = cosine_similarity(matrix[-1:], matrix[:-1])[0]
        
        matches = [{
            'submission_id': sub.id,
            'learner': sub.learner.user.full_name,
            'similarity_score': round(float(score) * 100, 2)
        } for (sub, _), score in zip(corpus, scores) if score > 0.3]
        matches.sort(key=lambda m: -m['similarity_score'])
        
        return {
            'similarity_score': round(float(max(scores)) * 100, 2),
            'matches': matches,
            'compared_with': len(corpus)
        }
    
    def detect_ai_generated_content(self, text):
        """Count stock phrases and patterns common in generated text (a weak hint)"""
        indicators_found = []
        ai_score = 0
        
        # Check for AI indicator phrases
        text_lower = text.lower()
        for indicator in self.ai_indicators:
            if indicator in text_lower:
                indicators_found.append(indicator)
                ai_score += 10
        
        # Check sentence structure patterns
        sentences = sent_tokenize(text)
        
        # AI-generated text often has consistent sentence length
        if len(sentences) > 5:
            lengths = [len(s.split()) for s in sentences]
            std_dev = statistics.pstdev(lengths)
            if std_dev < 5:  # Very consistent sentence length
                ai_score += 15
                indicators_found.append("Consistent sentence length pattern")
        
        # Check for overuse of transition words
        transition_words = ['however', 'therefore', 'furthermore', 'moreover', 'consequently']
        transition_count = sum(text_lower.count(word) for word in transition_words)
        if transition_count > len(sentences) * 0.5:
            ai_score += 10
            indicators_found.append("High transition word frequency")
        
        # Check for repetitive structure
        if 'firstly' in text_lower and 'secondly' in text_lower and 'thirdly' in text_lower:
            ai_score += 15
            indicators_found.append("Numbered point structure")
        
        # Calculate probability
        ai_probability = min(95, ai_score)
        
        return {
            'ai_probability': ai_probability,
            'indicators': indicators_found,
            'is_likely_ai': ai_probability > 60
        }
    
    def analyze_submission(self, submission_id):
        """Check a submission. Runs again each time, since classmates may have submitted since."""
        submission = db.session.get(Submission, submission_id)
        if not submission or not submission.files:
            return None, "No files to analyze"
        
        full_text = self.submission_text(submission)
        if not full_text:
            return None, "No readable text found. PDF, DOCX, TXT and code files can be checked."
        
        internal_result = self.check_internal_plagiarism(full_text, submission)
        ai_result = self.detect_ai_generated_content(full_text)
        
        check = PlagiarismCheck.query.filter_by(submission_id=submission_id).first()
        if not check:
            check = PlagiarismCheck(submission_id=submission_id)
            db.session.add(check)
        check.checked_at = local_now()
        check.similarity_score = internal_result['similarity_score']
        check.matched_sources = json.dumps({'internal': internal_result['matches']})
        check.ai_generated_probability = ai_result['ai_probability']
        check.detailed_report = json.dumps({
            'compared_with': internal_result['compared_with'],
            'web_checked': False,
            'ai_indicators': ai_result['indicators'],
            'text_length': len(full_text)
        })
        check.status = 'completed'
        submission.plagiarism_score = check.similarity_score
        db.session.commit()
        
        return check, None
    
    def get_plagiarism_report(self, submission_id):
        """Generate detailed plagiarism report"""
        check = PlagiarismCheck.query.filter_by(
            submission_id=submission_id
        ).first()
        
        if not check:
            return None
        
        report = {
            'submission_id': submission_id,
            'overall_similarity': check.similarity_score,
            'ai_probability': check.ai_generated_probability,
            'status': check.status,
            'checked_at': check.checked_at.isoformat(),
            'details': json.loads(check.detailed_report) if check.detailed_report else {},
            'matches': json.loads(check.matched_sources) if check.matched_sources else {}
        }
        
        # Add risk assessment
        if check.similarity_score > 50:
            report['risk_level'] = 'high'
            report['recommendation'] = 'Significant similarity detected. Manual review required.'
        elif check.similarity_score > 30:
            report['risk_level'] = 'medium'
            report['recommendation'] = 'Moderate similarity detected. Review recommended.'
        else:
            report['risk_level'] = 'low'
            report['recommendation'] = 'No significant issues detected.'
        
        if check.ai_generated_probability > 70:
            report['ai_risk'] = 'high'
            report['ai_recommendation'] = 'Many stock phrases found. Not proof: talk to the learner first.'
        elif check.ai_generated_probability > 40:
            report['ai_risk'] = 'medium'
            report['ai_recommendation'] = 'Some stock phrases found. Not proof of AI use.'
        
        return report
