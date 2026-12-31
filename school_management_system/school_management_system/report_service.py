from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_CENTER
from reportlab.graphics.shapes import Drawing
from reportlab.graphics.charts.barcharts import VerticalBarChart
import os
from datetime import date, datetime, time, timedelta
from xml.sax.saxutils import escape

from werkzeug.utils import secure_filename

from database import grade_letter
from models import db, Learner, Grade, Attendance, Class, ClassSubject, PaymentTransaction, Subject
from timeutils import local_now

class ReportGenerator:
    def __init__(self, folder='reports'):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.styles = getSampleStyleSheet()
        self.title_style = ParagraphStyle(
            'CustomTitle',
            parent=self.styles['Heading1'],
            fontSize=24,
            spaceAfter=30,
            alignment=TA_CENTER
        )
    
    def new_path(self, name):
        """A safe, unique file path, so a new report never replaces an older one"""
        stem = secure_filename(name.replace(' ', '_'))
        return os.path.join(self.folder, f'{stem}_{local_now():%Y%m%d%H%M%S%f}.pdf')
    
    def generate_academic_report(self, learner_id, term, academic_year):
        """Generate comprehensive academic report for a learner"""
        learner = db.session.get(Learner, learner_id)
        if not learner:
            return None
        
        filepath = self.new_path(f"academic_report_{learner.student_number}_{term}_{academic_year}")
        
        doc = SimpleDocTemplate(filepath, pagesize=A4)
        story = []
        
        # Title
        story.append(Paragraph("Academic Progress Report", self.title_style))
        story.append(Paragraph(f"{escape(learner.user.full_name)} - Grade {learner.grade}", self.styles['Heading2']))
        story.append(Paragraph(f"{escape(term)} - {escape(academic_year)}", self.styles['Normal']))
        story.append(Spacer(1, 20))
        
        # Student Information
        student_info = [
            ["Student Name:", learner.user.full_name],
            ["Student Number:", learner.student_number],
            ["Class:", learner.class_.name if learner.class_ else "N/A"],
            ["Date of Birth:", learner.date_of_birth.strftime('%Y-%m-%d') if learner.date_of_birth else "N/A"]
        ]
        
        info_table = Table(student_info, colWidths=[2*inch, 4*inch])
        info_table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('TEXTCOLOR', (0, 0), (0, -1), colors.grey),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ]))
        story.append(info_table)
        story.append(Spacer(1, 30))
        
        # Grades by Subject
        grades = Grade.query.filter_by(
            learner_id=learner.id,
            term=term,
            academic_year=academic_year
        ).order_by(Grade.subject_id, Grade.date).all()
        
        if grades:
            story.append(Paragraph("Subject Grades", self.styles['Heading3']))
            
            grade_data = [["Subject", "Assessment", "Score", "Grade", "Remarks"]]
            for grade in grades:
                subject = db.session.get(Subject, grade.subject_id)
                grade_data.append([
                    subject.name,
                    (grade.assessment_type or "-").title(),
                    f"{grade.score:g}/{grade.max_score:g}",
                    self.calculate_grade_letter(grade.score, grade.max_score),
                    Paragraph(escape(grade.remarks or "-"), self.styles["Normal"])
                ])
            
            # Calculate average
            avg_score = self.weighted_average(grades)
            grade_data.append(["Average", "", f"{avg_score:.1f}%", self.calculate_grade_letter(avg_score, 100), ""])
            
            grade_table = Table(grade_data, colWidths=[1.7*inch, 1.2*inch, 1*inch, 0.8*inch, 2*inch], repeatRows=1)
            grade_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 12),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
                ('BACKGROUND', (0, 1), (-1, -2), colors.beige),
                ('GRID', (0, 0), (-1, -1), 1, colors.black),
                ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
            ]))
            story.append(grade_table)
            
            # Add grade chart
            chart = self.create_grade_chart(grades)
            story.append(Spacer(1, 20))
            story.append(chart)
        else:
            story.append(Paragraph("No marks recorded for this term.", self.styles['Normal']))
        
        # Attendance Summary
        attendance_records = Attendance.query.filter_by(
            learner_id=learner.id
        ).filter(
            Attendance.date.between(date(int(academic_year), 1, 1), date(int(academic_year), 12, 31))
        ).all()
        
        if attendance_records:
            story.append(Spacer(1, 20))
            story.append(Paragraph("Attendance Summary", self.styles['Heading3']))
            
            present = sum(1 for r in attendance_records if r.status == 'present')
            absent = sum(1 for r in attendance_records if r.status == 'absent')
            late = sum(1 for r in attendance_records if r.status == 'late')
            total = len(attendance_records)
            
            attendance_data = [
                ["Status", "Days", "Percentage"],
                ["Present", present, f"{(present/total*100):.1f}%" if total > 0 else "0%"],
                ["Absent", absent, f"{(absent/total*100):.1f}%" if total > 0 else "0%"],
                ["Late", late, f"{(late/total*100):.1f}%" if total > 0 else "0%"],
                ["Total", total, "100%"]
            ]
            
            attendance_table = Table(attendance_data, colWidths=[2*inch, 1.5*inch, 1.5*inch])
            attendance_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('GRID', (0, 0), (-1, -1), 1, colors.black),
            ]))
            story.append(attendance_table)
        
        # Teacher Comments
        story.append(Spacer(1, 30))
        story.append(Paragraph("Teacher's Comments:", self.styles['Heading4']))
        for _ in range(3):  # left blank for the teacher to write on
            story.append(Paragraph("_" * 80, self.styles['Normal']))
            story.append(Spacer(1, 10))
        
        # Build PDF
        doc.build(story)
        return filepath
    
    def generate_class_report(self, class_id, term, academic_year):
        """Generate class performance report"""
        class_obj = db.session.get(Class, class_id)
        if not class_obj:
            return None
        
        filepath = self.new_path(f"class_report_{class_obj.name}_{term}_{academic_year}")
        
        doc = SimpleDocTemplate(filepath, pagesize=A4)
        story = []
        
        story.append(Paragraph("Class Performance Report", self.title_style))
        story.append(Paragraph(f"{escape(class_obj.name)} - {escape(term)} {escape(academic_year)}", self.styles['Heading2']))
        story.append(Spacer(1, 20))
        
        # Class Statistics
        learners = class_obj.learners.all()
        total_students = len(learners)
        
        # Calculate class averages per subject
        subjects = Subject.query.join(ClassSubject).filter(
            ClassSubject.class_id == class_id).order_by(Subject.name).all()
        story.append(Paragraph(f"Learners: {total_students}", self.styles['Normal']))
        story.append(Spacer(1, 10))
        
        subject_data = [["Subject", "Class Average", "Highest", "Lowest"]]
        for subject in subjects:
            grades = Grade.query.filter(
                Grade.subject_id == subject.id,
                Grade.term == term,
                Grade.academic_year == academic_year,
                Grade.learner_id.in_([l.id for l in learners])
            ).all()
            
            if grades:
                scores = [g.percentage for g in grades]
                subject_data.append([
                    subject.name,
                    f"{sum(scores)/len(scores):.1f}%",
                    f"{max(scores):.1f}%",
                    f"{min(scores):.1f}%"
                ])
        
        if len(subject_data) > 1:
            subject_table = Table(subject_data, colWidths=[2.5*inch, 1.5*inch, 1.5*inch, 1.5*inch])
            subject_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('GRID', (0, 0), (-1, -1), 1, colors.black),
            ]))
            story.append(subject_table)
        else:
            story.append(Paragraph("No marks recorded for this term.", self.styles['Normal']))
        
        doc.build(story)
        return filepath
    
    def generate_financial_report(self, start_date, end_date):
        """Generate financial report"""
        filepath = self.new_path(f"financial_report_{start_date}_{end_date}")
        
        doc = SimpleDocTemplate(filepath, pagesize=A4)
        story = []
        
        story.append(Paragraph("Financial Report", self.title_style))
        story.append(Paragraph(f"Period: {start_date} to {end_date}", self.styles['Normal']))
        story.append(Spacer(1, 20))
        
        # Payments received in the period
        payments = PaymentTransaction.query.filter(
            PaymentTransaction.status == 'completed',
            PaymentTransaction.completed_at >= datetime.combine(start_date, time.min),
            PaymentTransaction.completed_at < datetime.combine(end_date + timedelta(days=1), time.min)
        ).all()
        
        total_collected = sum(p.amount for p in payments)
        total_by_type = {}
        for payment in payments:
            fee_type = payment.fee.fee_type if payment.fee else 'Other'
            total_by_type[fee_type] = total_by_type.get(fee_type, 0) + payment.amount
        
        # Summary table
        summary_data = [["Category", "Amount (R)"]]
        summary_data.append(["Total Collected", f"{total_collected:,.2f}"])
        for fee_type, amount in total_by_type.items():
            summary_data.append([fee_type, f"{amount:,.2f}"])
        
        summary_table = Table(summary_data, colWidths=[3*inch, 2*inch])
        summary_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('GRID', (0, 0), (-1, -1), 1, colors.black),
            ('FONTNAME', (0, 1), (0, 1), 'Helvetica-Bold'),
        ]))
        story.append(summary_table)
        
        doc.build(story)
        return filepath
    
    def generate_attendance_report(self, class_id, month, year):
        """Generate monthly attendance report"""
        class_obj = db.session.get(Class, class_id)
        if not class_obj:
            return None
        
        filepath = self.new_path(f"attendance_report_{class_obj.name}_{month}_{year}")
        
        doc = SimpleDocTemplate(filepath, pagesize=A4)
        story = []
        
        story.append(Paragraph("Monthly Attendance Report", self.title_style))
        story.append(Paragraph(f"{escape(class_obj.name)} - {month}/{year}", self.styles['Heading2']))
        story.append(Spacer(1, 20))
        
        # Get attendance data
        start_date = date(year, month, 1)
        if month == 12:
            end_date = date(year + 1, 1, 1)
        else:
            end_date = date(year, month + 1, 1)
        
        learners = class_obj.learners.all()
        
        attendance_data = [["Student Name", "Present", "Absent", "Late", "Attendance %"]]
        for learner in learners:
            records = Attendance.query.filter(
                Attendance.learner_id == learner.id,
                Attendance.date >= start_date,
                Attendance.date < end_date
            ).all()
            
            if records:
                present = sum(1 for r in records if r.status == 'present')
                absent = sum(1 for r in records if r.status == 'absent')
                late = sum(1 for r in records if r.status == 'late')
                total = len(records)
                percentage = (present / total * 100) if total > 0 else 0
                
                attendance_data.append([
                    learner.user.full_name,
                    present,
                    absent,
                    late,
                    f"{percentage:.1f}%"
                ])
        
        attendance_table = Table(attendance_data, colWidths=[2.5*inch, 1*inch, 1*inch, 1*inch, 1.5*inch])
        attendance_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ]))
        story.append(attendance_table)
        
        doc.build(story)
        return filepath
    
    def calculate_grade_letter(self, score, max_score):
        """Calculate letter grade from score"""
        return grade_letter(score / max_score * 100 if max_score else 0)
    
    @staticmethod
    def weighted_average(grades):
        """Average percentage, counting each mark by its weight"""
        weight = sum(g.weight or 1 for g in grades)
        return sum(g.percentage * (g.weight or 1) for g in grades) / weight
    
    def generate_payment_receipt(self, transaction):
        """Generate a receipt for a completed payment"""
        filepath = self.new_path(f"receipt_{transaction.transaction_id}")
        fee, learner = transaction.fee, transaction.fee.learner if transaction.fee else None
        rows = [["Receipt number", transaction.transaction_id],
                ["Date", f"{transaction.completed_at:%d %B %Y %H:%M}"],
                ["Amount", f"R {transaction.amount:,.2f}"],
                ["Method", (transaction.payment_method or "-").upper()],
                ["Reference", transaction.reference or "-"]]
        if fee:
            rows += [["Fee", f"{fee.fee_type} ({fee.term or '-'} {fee.academic_year or ''})"],
                     ["Still outstanding", f"R {fee.outstanding:,.2f}"]]
        if learner:
            rows += [["Learner", f"{learner.user.full_name} ({learner.student_number})"]]
        table = Table(rows, colWidths=[2*inch, 4*inch])
        table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                                   ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold')]))
        SimpleDocTemplate(filepath, pagesize=A4).build([Paragraph("Payment Receipt", self.title_style), table])
        return filepath
    
    def create_grade_chart(self, grades):
        """Create a bar chart for grades"""
        drawing = Drawing(400, 200)
        chart = VerticalBarChart()
        chart.x = 50
        chart.y = 50
        chart.width = 300
        chart.height = 125
        
        by_subject = {}
        for grade in grades:
            by_subject.setdefault(grade.subject.name[:14], []).append(grade)
        subjects = list(by_subject)
        scores = [self.weighted_average(rows) for rows in by_subject.values()]
        
        chart.data = [scores]
        chart.categoryAxis.categoryNames = subjects
        chart.categoryAxis.labels.boxAnchor = 'ne'
        chart.categoryAxis.labels.angle = 45
        chart.valueAxis.valueMin = 0
        chart.valueAxis.valueMax = 100
        chart.valueAxis.valueStep = 20
        
        chart.bars[0].fillColor = colors.blue
        
        drawing.add(chart)
        return drawing
