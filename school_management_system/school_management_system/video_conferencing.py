import os
import secrets
import string
from datetime import timedelta
from urllib.parse import urlparse

import requests

from access import class_ids_for
from models import db, Class, Teacher, VirtualClass, VirtualClassAttendee
from timeutils import local_now

class VideoConferenceService:
    def __init__(self):
        # Zoom Server-to-Server OAuth app (Zoom switched off the old API key/secret logins)
        self.zoom_account_id = os.environ.get('ZOOM_ACCOUNT_ID')
        self.zoom_client_id = os.environ.get('ZOOM_CLIENT_ID')
        self.zoom_client_secret = os.environ.get('ZOOM_CLIENT_SECRET')
        self.zoom_user_id = os.environ.get('ZOOM_USER_ID', 'me')
        
        # Google Meet configuration
        self.google_credentials_file = os.environ.get('GOOGLE_CREDENTIALS_FILE')
        self.google_token_file = os.environ.get('GOOGLE_TOKEN_FILE', 'token.json')
        
        self.google_service = None
        
        self.initialize_services()
    
    def initialize_services(self):
        """Initialize video conferencing services"""
        if self.google_credentials_file and os.path.exists(self.google_credentials_file):
            self.initialize_google_meet()
    
    def initialize_google_meet(self):
        """Initialize Google Meet service"""
        try:
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
            creds = None
            if os.path.exists(self.google_token_file):
                creds = Credentials.from_authorized_user_file(self.google_token_file, 
                    ['https://www.googleapis.com/auth/calendar'])
            
            if not creds or not creds.valid:
                flow = InstalledAppFlow.from_client_secrets_file(
                    self.google_credentials_file,
                    ['https://www.googleapis.com/auth/calendar']
                )
                creds = flow.run_local_server(port=0)
                
                with open(self.google_token_file, 'w') as token:
                    token.write(creds.to_json())
            
            self.google_service = build('calendar', 'v3', credentials=creds)
            
        except Exception as e:
            print(f"Failed to initialize Google Meet: {e}")
    
    def zoom_configured(self):
        return bool(self.zoom_account_id and self.zoom_client_id and self.zoom_client_secret)
    
    def available_platforms(self):
        platforms = [('link', 'My own meeting link'), ('jitsi', 'Jitsi Meet (free, no setup)')]
        if self.zoom_configured():
            platforms.append(('zoom', 'Zoom'))
        if self.google_service:
            platforms.append(('google_meet', 'Google Meet'))
        return platforms
    
    def zoom_request(self, method, path, **kwargs):
        """Call the Zoom API with a fresh access token"""
        token = requests.post(
            'https://zoom.us/oauth/token',
            params={'grant_type': 'account_credentials', 'account_id': self.zoom_account_id},
            auth=(self.zoom_client_id, self.zoom_client_secret), timeout=15)
        token.raise_for_status()
        response = requests.request(
            method, f'https://api.zoom.us/v2{path}',
            headers={'Authorization': f"Bearer {token.json()['access_token']}"}, timeout=15, **kwargs)
        response.raise_for_status()
        return response.json()
    
    def create_zoom_meeting(self, title, start_time, duration=60, password=None, settings=None):
        """Create a Zoom meeting"""
        if not self.zoom_configured():
            return None, "Zoom service not configured"
        
        try:
            meeting_data = {
                'topic': title,
                'type': 2,  # Scheduled meeting
                'start_time': start_time.strftime('%Y-%m-%dT%H:%M:%S'),
                'duration': duration,
                'timezone': 'Africa/Johannesburg',
                'password': password or self.generate_meeting_password(),
                'settings': {
                    'host_video': True,
                    'participant_video': True,
                    'join_before_host': True,
                    'mute_upon_entry': True,
                    'waiting_room': False,
                    'auto_recording': 'cloud',
                    **(settings or {})
                }
            }
            
            meeting_info = self.zoom_request('POST', f'/users/{self.zoom_user_id}/meetings', json=meeting_data)
            
            return {
                'meeting_id': str(meeting_info['id']),
                'meeting_url': meeting_info['join_url'],
                'password': meeting_info.get('password'),
                'start_url': meeting_info.get('start_url'),
                'platform': 'zoom'
            }, None
            
        except Exception as e:
            return None, str(e)
    
    def create_google_meet(self, title, start_time, end_time, attendees=None, description=None):
        """Create Google Meet meeting"""
        if not self.google_service:
            return None, "Google Meet service not configured"
        
        try:
            event = {
                'summary': title,
                'description': description or title,
                'start': {
                    'dateTime': start_time.isoformat(),
                    'timeZone': 'Africa/Johannesburg',
                },
                'end': {
                    'dateTime': end_time.isoformat(),
                    'timeZone': 'Africa/Johannesburg',
                },
                'conferenceData': {
                    'createRequest': {
                        'requestId': f"school-meet-{local_now().timestamp()}",
                        'conferenceSolutionKey': {
                            'type': 'hangoutsMeet'
                        }
                    }
                },
                'attendees': [{'email': email} for email in (attendees or [])]
            }
            
            event = self.google_service.events().insert(
                calendarId='primary',
                body=event,
                conferenceDataVersion=1
            ).execute()
            
            meeting_url = event.get('hangoutLink')
            meeting_id = event['id']
            
            return {
                'meeting_id': meeting_id,
                'meeting_url': meeting_url,
                'platform': 'google_meet',
                'calendar_event_id': event['id']
            }, None
            
        except Exception as e:
            return None, str(e)
    
    def schedule_virtual_class(self, class_id, subject_id, teacher_id, title, start_time, 
                              duration=60, platform='link', recurrence=None, meeting_url=None):
        """Schedule a virtual class"""
        teacher = db.session.get(Teacher, teacher_id) if teacher_id else None
        class_obj = db.session.get(Class, class_id)
        
        if not teacher or not class_obj:
            return None, "Invalid teacher or class"
        
        # Create meeting
        if platform == 'link':
            parsed = urlparse(meeting_url or '')
            if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                return None, "Paste the full meeting link, starting with https://"
            meeting_data, error = {'meeting_id': None, 'meeting_url': meeting_url}, None
        elif platform == 'jitsi':
            room = f'school-{secrets.token_urlsafe(12)}'
            meeting_data, error = {'meeting_id': room, 'meeting_url': f'https://meet.jit.si/{room}'}, None
        elif platform == 'zoom':
            meeting_data, error = self.create_zoom_meeting(title, start_time, duration)
        elif platform == 'google_meet':
            end_time = start_time + timedelta(minutes=duration)
            meeting_data, error = self.create_google_meet(title, start_time, end_time)
        else:
            return None, "Unsupported platform"
        
        if error:
            return None, error
        
        # Save virtual class record
        virtual_class = VirtualClass(
            title=title,
            class_id=class_id,
            subject_id=subject_id,
            teacher_id=teacher_id,
            meeting_id=meeting_data['meeting_id'],
            meeting_url=meeting_data['meeting_url'],
            meeting_password=meeting_data.get('password'),
            start_time=start_time,
            end_time=start_time + timedelta(minutes=duration),
            duration=duration,
            recurrence=recurrence,
            platform=platform
        )
        
        db.session.add(virtual_class)
        db.session.commit()
        
        # Send notifications to students
        self.notify_students(virtual_class, class_obj, teacher)
        
        return virtual_class, None
    
    def notify_students(self, virtual_class, class_obj, teacher):
        """Notify students about virtual class"""
        from email_service import send_email
        from sms_service import SMSService
        
        sms_service = SMSService()
        
        learners = class_obj.learners.all()
        
        for learner in learners:
            # Send email
            if learner.user.email_notifications:
                send_email(
                    learner.user.email,
                    f"Virtual Class Scheduled: {virtual_class.title}",
                    "virtual_class_notification",
                    learner=learner,
                    virtual_class=virtual_class,
                    teacher=teacher
                )
            
            # Send SMS if parent has phone number
            if learner.parent and learner.parent.user.phone:
                message = f"Virtual Class: {virtual_class.title} with {teacher.user.full_name} on {virtual_class.start_time.strftime('%d %b at %H:%M')}. Join: {virtual_class.meeting_url}"
                sms_service.send_sms(learner.parent.user.phone, message, notification_type='virtual_class')
    
    def get_meeting_recordings(self, meeting_id, platform='zoom'):
        """Get recordings for a meeting"""
        if platform == 'zoom':
            return self.get_zoom_recordings(meeting_id)
        
        return None, "Unsupported platform"
    
    def get_zoom_recordings(self, meeting_id):
        """Get Zoom meeting recordings"""
        if not self.zoom_configured():
            return None, "Zoom service not configured"
        
        try:
            recordings = self.zoom_request('GET', f'/meetings/{meeting_id}/recordings')
            
            recording_files = []
            for file in recordings.get('recording_files', []):
                recording_files.append({
                    'id': file['id'],
                    'type': file.get('recording_type'),
                    'url': file['download_url'],
                    'duration': file.get('duration', 0),
                    'size': file.get('file_size', 0)
                })
            
            return recording_files, None
            
        except Exception as e:
            return None, str(e)
    
    def track_attendance(self, virtual_class_id, learner_id):
        """Record the first time a learner joins"""
        attendee = VirtualClassAttendee.query.filter_by(
            virtual_class_id=virtual_class_id,
            learner_id=learner_id
        ).first()
        
        if not attendee:
            attendee = VirtualClassAttendee(
                virtual_class_id=virtual_class_id,
                learner_id=learner_id,
                join_time=local_now()
            )
            db.session.add(attendee)
            db.session.commit()
        return attendee
    
    def generate_meeting_password(self, length=6):
        """Generate random meeting password"""
        return ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(length))
    
    def visible_classes(self, user):
        """Active virtual classes for the user's own classes (all for admin)"""
        query = VirtualClass.query.filter_by(is_active=True)
        if user.role != 'admin':
            query = query.filter(VirtualClass.class_id.in_(class_ids_for(user)))
        return query
    
    def get_upcoming_classes(self, user):
        """Classes in progress or still to come"""
        return self.visible_classes(user).filter(
            VirtualClass.end_time > local_now()).order_by(VirtualClass.start_time).all()
    
    def get_past_classes(self, user, limit=10):
        return self.visible_classes(user).filter(
            VirtualClass.end_time <= local_now()).order_by(VirtualClass.start_time.desc()).limit(limit).all()
