# 🏫 SA School Management System

A comprehensive, School Management System designed specifically for South African educational institutions. Built with Flask, this system provides role-based access for administrators, teachers, learners, parents, and accountants with advanced features including AI-powered analytics, virtual classrooms, payment processing, and real-time notifications.

![SA School Management System](https://images.unsplash.com/photo-1580582932707-520aed937b7b?w=1200&auto=format&fit=crop&q=80)

## 📋 Table of Contents

- [Features](#-features)
- [Technology Stack](#-technology-stack)
- [Installation](#-installation)
- [Configuration](#-configuration)
- [User Roles & Access](#-user-roles--access)
- [Mobile App Integration](#-mobile-app-integration)
- [Tests](#-tests)

## ✨ Features

### Core Features
- 🔐 **Role-Based Access Control** - Five distinct user roles with customized dashboards
- 👥 **User Management** - Complete CRUD operations for all user types
- 📚 **Class & Subject Management** - Organize classes, subjects, and timetables
- 📝 **Assignment Management** - Create, submit, and grade assignments
- 📊 **Grade Tracking** - Comprehensive grade book with analytics
- 📅 **Attendance Management** - Daily attendance with reporting
- 💰 **Fee Management** - Track payments, generate invoices, send reminders
- 📢 **Announcements & Notifications** - School-wide and targeted communications

### Advanced Features
- 🤖 **Early Warning** - Expected marks and a rule-based dropout risk score
- 🔍 **Similarity Checking** - Compares each submission with classmates' work (no web search)
- 🎥 **Virtual Classrooms** - Any meeting link or Jitsi out of the box; Zoom and Google Meet with keys
- 💳 **Payments** - EFT with proof and accountant approval; Stripe and PayPal with keys
- 📱 **Mobile API** - RESTful API with JWT authentication
- 📧 **Email Notifications** - Automated alerts for all activities
- 📲 **SMS Notifications** - Twilio and Africa's Talking integration
- 📈 **Advanced Reporting** - PDF reports for academics, attendance, and finances
- 📂 **File Management** - Secure upload and storage system

### Security Features
- 🔒 Password hashing with Werkzeug
- 🛡️ JWT token-based API authentication
- 🔑 Session management with Flask-Login
- ✅ Input validation and sanitization
- 🚫 CSRF protection

## 🛠 Technology Stack

### Backend
- **Framework**: Flask 3
- **Database**: SQLAlchemy ORM with SQLite/PostgreSQL support
- **Authentication**: Flask-Login, Flask-JWT-Extended
- **Email**: Flask-Mail
- **SMS**: Twilio, Africa's Talking
- **Payments**: Stripe, PayPal SDK
- **Video**: Jitsi, Zoom API, Google Calendar API
- **ML**: Scikit-learn
- **PDF Generation**: ReportLab

### Frontend
- **HTML5/CSS3**: Custom responsive design
- **JavaScript**: ES6+ with Chart.js for visualizations
- **CSS Framework**: Bootstrap 5
- **Icons**: Font Awesome 6
- **Charts**: Chart.js

### Mobile API
- **REST Framework**: Flask-RESTful
- **Authentication**: JWT tokens
- **CORS**: Flask-CORS

## 📦 Installation

You need Python 3.10 or newer.

```bash
git clone https://github.com/Siqiniseko/School-Management-System.git
cd School-Management-System/school_management_system/school_management_system

python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

python app.py
```

Open http://127.0.0.1:5000. The first start creates `instance/school.db` with a sample school. Delete the `instance` folder to start again.

## ⚙ Configuration

Copy `.env.example` to `.env` and fill in what you need. Online services stay hidden until they have keys, and need their package from `requirements-optional.txt`.

**Before using this with real learners**, start with an empty `instance` folder and set:

- `DEMO_MODE=0` and `ADMIN_PASSWORD`: removes the sample people and the one-click logins
- `SECRET_KEY`, and `COOKIE_SECURE=1` behind HTTPS

Run it with a production server, for example `gunicorn -w 2 app:app`. Start one worker first on a new database so the tables are created once.

## 👥 User Roles & Access

| Role | Demo login | Can do |
|---|---|---|
| Admin | `admin` / `admin123` | People, classes, subjects, timetable, fees, notices, everything below |
| Teacher | `zanele.dlamini` / `teacher123` | Registers, marks, assignments and virtual classes for own classes |
| Learner | `thabo.ndlovu` / `learner123` | Submit work, see own marks, timetable and fees |
| Parent | `parent.ndlovu` / `parent123` | See own children, report EFT payments, request meetings |
| Accountant | `finance.officer` / `account123` | Fees, payments, financial reports |

## 📱 Mobile App Integration

Log in at `POST /api/mobile/auth/login` with `username` and `password`, then send `Authorization: Bearer <access_token>`.

| Endpoint | Methods |
|---|---|
| `/api/mobile/auth/refresh` | POST (with the refresh token) |
| `/api/mobile/dashboard` | GET |
| `/api/mobile/assignments`, `/assignments/<id>` | GET |
| `/api/mobile/assignments/<id>/submit` | POST (multipart `files`) |
| `/api/mobile/attendance`, `/grades`, `/timetable` | GET |
| `/api/mobile/messages` | GET, POST |
| `/api/mobile/payments` | GET, POST (report an EFT) |
| `/api/mobile/virtual-classes`, `/virtual-classes/<id>` | GET, POST to join |

## 🧪 Tests

```bash
pip install pytest
python -m pytest
```
