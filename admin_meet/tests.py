import uuid
from datetime import timedelta

from asgiref.sync import async_to_sync
from channels.sessions import SessionMiddlewareStack
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

import admin_meet.routing
from admin_meet.consumers import ROOMS
from admin_meet.models import (
    AdminProfile,
    Assignment,
    AssignmentSubmission,
    Attendance,
    Batch,
    BatchEnrollment,
    CourseCurriculum,
    LiveClass,
    SubscriptionReactivationRequest,
    SubscriptionRequest,
    SuperAdminProfile,
)
from admin_meet.schedule_utils import auto_complete_expired_sessions, evaluate_batch_slot
from admin_meet.session_auth import hash_password
from admin_meet.subscription_utils import enforce_expired_subscriptions
from admin_meet.superadmin_views import _build_admin_stats
from admin_meet.views import compute_batch_metrics
from student.models import StudentProfile
from trainer.models import TrainerProfile


class SessionPortalFlowTests(TestCase):
    def setUp(self):
        self.trainer = TrainerProfile.objects.create(
            trainer_full_name='Chandra Trainer',
            trainer_username='trainer_demo',
            trainer_password=hash_password('secret123'),
            trainer_mobile='9999990001',
            trainer_email='trainer@example.com',
            trainer_status='active',
        )
        self.student1 = StudentProfile.objects.create(
            student_fullname='Rahul Student',
            student_username='rahul_s',
            student_email='rahul@example.com',
            student_password=hash_password('pass123'),
        )
        self.student2 = StudentProfile.objects.create(
            student_fullname='Priya Unenrolled',
            student_username='priya_u',
            student_email='priya@example.com',
            student_password='plainpassword',  # Also verify plain admin-created password support
        )
        self.course = CourseCurriculum.objects.create(
            course_title='Python Full Stack',
            course_status='published',
        )
        now_local = timezone.localtime()
        self.batch = Batch.objects.create(
            course=self.course,
            trainer=self.trainer,
            batch_title='Python Batch 1',
            start_time=(now_local - timedelta(minutes=15)).time().replace(second=0, microsecond=0),
            end_time=(now_local + timedelta(minutes=45)).time().replace(second=0, microsecond=0),
            batch_days='daily',
            batch_status='on_going',
        )
        BatchEnrollment.objects.create(batch=self.batch, student=self.student1, status='active')

    def test_unauthenticated_redirects(self):
        resp_t = self.client.get(reverse('trainer_dashboard'))
        self.assertRedirects(resp_t, reverse('trainer_login'))

        resp_s = self.client.get(reverse('student_dashboard'))
        self.assertRedirects(resp_s, reverse('student_login'))

    def test_trainer_and_student_session_login_and_live_session_visibility(self):
        trainer_client = Client()
        student_client = Client()
        other_student_client = Client()

        # Trainer login via pure session
        resp = trainer_client.post(reverse('trainer_login'), {
            'username': 'trainer_demo',
            'password': 'secret123',
        })
        self.assertRedirects(resp, reverse('trainer_dashboard'))
        self.assertEqual(trainer_client.session.get('trainer_id'), str(self.trainer.trainer_id))
        self.assertNotIn('_auth_user_id', trainer_client.session)

        # Trainer starts a live session for Batch 1
        start_resp = trainer_client.post(reverse('trainer_start_session', args=[self.batch.batch_id]), {
            'session_title': 'Live Session 1: Views & Sessions',
        })
        live_class = LiveClass.objects.get(batch=self.batch)
        self.assertEqual(live_class.status, 'active')
        self.assertRedirects(start_resp, reverse('trainer_meet_room', args=[live_class.meeting_id]))

        # Enrolled student logs in and sees the live session on dashboard
        s_resp = student_client.post(reverse('student_login'), {
            'username': 'rahul_s',
            'password': 'pass123',
        })
        self.assertRedirects(s_resp, reverse('student_dashboard'))
        self.assertEqual(student_client.session.get('student_id'), str(self.student1.student_id))
        self.assertNotIn('_auth_user_id', student_client.session)

        dash = student_client.get(reverse('student_dashboard'))
        self.assertContains(dash, 'Live Session 1: Views &amp; Sessions')
        self.assertContains(dash, reverse('student_meeting_room', args=[live_class.meeting_id]))

        # Enrolled student can open the meeting room page
        meet_resp = student_client.get(reverse('student_meeting_room', args=[live_class.meeting_id]))
        self.assertEqual(meet_resp.status_code, 200)
        self.assertContains(meet_resp, 'Waiting for Trainer Approval')

        # Unenrolled student (using plain-text password) does NOT see the live session
        other_resp = other_student_client.post(reverse('student_login'), {
            'username': 'priya_u',
            'password': 'plainpassword',
        })
        self.assertRedirects(other_resp, reverse('student_dashboard'))
        other_dash = other_student_client.get(reverse('student_dashboard'))
        self.assertNotContains(other_dash, live_class.meeting_id)

        # Unenrolled student redirected if trying to access meeting URL directly
        blocked = other_student_client.get(reverse('student_meeting_room', args=[live_class.meeting_id]))
        self.assertRedirects(blocked, reverse('student_dashboard'))

    def test_full_dynamic_crud_and_pages_render_cleanly(self):
        # Portal page
        self.assertEqual(self.client.get(reverse('portal_home')).status_code, 200)

        t_client = Client()
        t_client.post(reverse('trainer_login'), {'username': 'trainer_demo', 'password': 'secret123'})

        # Trainer pages render cleanly and admin-only actions are NOT exposed
        dash_resp = t_client.get(reverse('trainer_dashboard'))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertNotContains(dash_resp, 'New Course Batch')

        students_resp = t_client.get(reverse('trainer_students'))
        self.assertEqual(students_resp.status_code, 200)
        self.assertContains(students_resp, 'Rahul Student')
        self.assertNotContains(students_resp, 'Priya Unenrolled')  # Only students in trainer's batches
        self.assertNotContains(students_resp, 'Add New Student')

        self.assertEqual(t_client.get(reverse('trainer_reports')).status_code, 200)

        batch_resp = t_client.get(reverse('trainer_batch_details', args=[self.batch.batch_id]))
        self.assertEqual(batch_resp.status_code, 200)
        self.assertNotContains(batch_resp, 'Enroll Student')
        self.assertNotContains(batch_resp, 'Delete Batch')

        # Admin-only endpoints are removed from trainer routes (return 404)
        self.assertEqual(t_client.post('/trainer/batch/create/', {'batch_title': 'Unauthorized'}).status_code, 404)
        self.assertEqual(t_client.post(f'/trainer/batch/{self.batch.batch_id}/delete/').status_code, 404)
        self.assertEqual(t_client.post(f'/trainer/batch/{self.batch.batch_id}/enroll/').status_code, 404)

        # Admin enrolls a new student into the batch
        new_student = StudentProfile.objects.create(
            student_username='new_stud',
            student_email='new@example.com',
            student_password=hash_password('newpassword'),
            student_fullname='New Student',
        )
        BatchEnrollment.objects.create(batch=self.batch, student=new_student, status='active')

        # Create assignment
        a_resp = t_client.post(reverse('trainer_create_assignment', args=[self.batch.batch_id]), {
            'assignment_title': 'Django Sessions Task',
            'question': 'Implement session auth.',
            'total_marks': '100',
            'due_date': '2026-12-30T23:59',
            'allow_resubmission': 'on',
        })
        self.assertRedirects(a_resp, reverse('trainer_batch_details', args=[self.batch.batch_id]))
        assignment = Assignment.objects.get(assignment_title='Django Sessions Task')

        # Student logs in, opens batch detail, submits assignment
        s_client = Client()
        s_client.post(reverse('student_login'), {'username': 'new_stud', 'password': 'newpassword'})
        self.assertEqual(s_client.get(reverse('student_batch_details', args=[self.batch.batch_id])).status_code, 200)

        sub_resp = s_client.post(reverse('student_submit_assignment', args=[assignment.assignment_id]), {
            'submission_text': 'Completed using Django sessions!',
            'task_github_link': 'https://github.com/example/repo',
        })
        self.assertRedirects(sub_resp, reverse('student_batch_details', args=[self.batch.batch_id]))
        submission = AssignmentSubmission.objects.get(assignment=assignment, student=new_student)

        # Trainer grades submission
        g_resp = t_client.post(reverse('trainer_grade_submission', args=[submission.submission_id]), {
            'marks_obtained': '95',
            'feedback': 'Great session implementation!',
        })
        self.assertRedirects(g_resp, reverse('trainer_batch_details', args=[self.batch.batch_id]))
        submission.refresh_from_db()
        self.assertEqual(submission.submitted_status, 'evaluated')
        self.assertEqual(submission.grade, 'A+')

        # Logout clears only respective session key
        t_client.get(reverse('trainer_logout'))
        self.assertNotIn('trainer_id', t_client.session)
        s_client.get(reverse('student_logout'))
        self.assertNotIn('student_id', s_client.session)


class InstituteAdminPanelTests(TestCase):
    def test_admin_panel_full_lifecycle_records_and_attendance(self):
        client = Client()

        # Unauthenticated redirects to admin panel login
        self.assertRedirects(client.get(reverse('admin_panel_dashboard')), reverse('admin_panel_login'))

        # Admin account provisioned by Super Admin (no self-registration on admin_panel_login)
        today = timezone.localdate()
        AdminProfile.objects.create(
            admin_fullname='Chief Admin',
            admin_username='admin_chief',
            admin_email='chief@academy.edu',
            admin_password=hash_password('adminpassword'),
            subscription_plan='yearly',
            subscription_price=11999,
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=365),
            is_active=True,
        )

        login_resp = client.post(reverse('admin_panel_login'), {
            'username': 'admin_chief',
            'password': 'adminpassword',
        })
        self.assertRedirects(login_resp, reverse('admin_panel_dashboard'))
        self.assertIn('admin_id', client.session)
        self.assertNotIn('_auth_user_id', client.session)
        self.assertEqual(AdminProfile.objects.count(), 1)

        # Create Course
        c_resp = client.post(reverse('admin_panel_courses'), {
            'course_title': 'Django Backend Mastery',
            'course_duration': '8 Weeks',
            'course_status': 'published',
        })
        self.assertRedirects(c_resp, reverse('admin_panel_courses'))
        course = CourseCurriculum.objects.get(course_title='Django Backend Mastery')

        # Register Trainer
        t_resp = client.post(reverse('admin_panel_trainers'), {
            'trainer_full_name': 'Arjun Trainer',
            'trainer_username': 'arjun_t',
            'trainer_email': 'arjun@academy.edu',
            'trainer_mobile': '9888877776',
            'trainer_password': 'trainerpass',
            'trainer_skills': 'Python, Django, Channels',
            'trainer_experience': '5',
        })
        self.assertRedirects(t_resp, reverse('admin_panel_trainers'))
        trainer = TrainerProfile.objects.get(trainer_username='arjun_t')

        # Register 2 Students
        client.post(reverse('admin_panel_students'), {
            'student_fullname': 'Kiran One',
            'student_username': 'kiran_1',
            'student_email': 'kiran1@academy.edu',
            'student_password': 'studpass',
        })
        client.post(reverse('admin_panel_students'), {
            'student_fullname': 'Meera Two',
            'student_username': 'meera_2',
            'student_email': 'meera2@academy.edu',
            'student_password': 'studpass',
        })
        st1 = StudentProfile.objects.get(student_username='kiran_1')
        st2 = StudentProfile.objects.get(student_username='meera_2')

        # Create Batch for Trainer with structured start_time & end_time + 20 planned sessions
        b_resp = client.post(reverse('admin_panel_batches'), {
            'batch_title': 'Django Evening Batch',
            'course_id': str(course.course_id),
            'trainer_id': str(trainer.trainer_id),
            'start_time': '19:00',
            'end_time': '20:00',
            'batch_days': 'mon_fri',
            'total_batch_duration_in_sessions': '20',
            'batch_status': 'on_going',
        })
        batch = Batch.objects.get(batch_title='Django Evening Batch')
        self.assertRedirects(b_resp, reverse('admin_panel_batch_detail', args=[batch.batch_id]))
        self.assertEqual(batch.start_time.strftime('%H:%M'), '19:00')
        self.assertEqual(batch.end_time.strftime('%H:%M'), '20:00')
        self.assertEqual(batch.batch_days, 'mon_fri')

        # Multi-allocate both students to the batch
        alloc_resp = client.post(reverse('admin_panel_allocate_students', args=[batch.batch_id]), {
            'student_ids': [str(st1.student_id), str(st2.student_id)],
        })
        self.assertRedirects(alloc_resp, reverse('admin_panel_batch_detail', args=[batch.batch_id]))
        batch.refresh_from_db()
        self.assertEqual(batch.total_strength, 2)

        # Create 2 completed sessions with actual durations (90m and 60m -> avg 75m)
        now = timezone.now()
        lc1 = LiveClass.objects.create(
            batch=batch,
            session_title='Session 1: Models',
            meeting_id=uuid.uuid4().hex[:12],
            scheduled_date=timezone.localdate() - timedelta(days=2),
            starting_time=timezone.localtime().time().replace(microsecond=0),
            ending_time=(timezone.localtime() + timedelta(hours=1)).time().replace(microsecond=0),
            actual_start_time=now - timedelta(days=2, minutes=90),
            actual_end_time=now - timedelta(days=2),
            created_by=trainer,
            status='completed',
        )
        LiveClass.objects.create(
            batch=batch,
            session_title='Session 2: Views',
            meeting_id=uuid.uuid4().hex[:12],
            scheduled_date=timezone.localdate() - timedelta(days=1),
            starting_time=timezone.localtime().time().replace(microsecond=0),
            ending_time=(timezone.localtime() + timedelta(hours=1)).time().replace(microsecond=0),
            actual_start_time=now - timedelta(days=1, minutes=60),
            actual_end_time=now - timedelta(days=1),
            created_by=trainer,
            status='completed',
        )

        # Verify batch metrics computation
        metrics = compute_batch_metrics(batch)
        self.assertEqual(metrics['enrolled_count'], 2)
        self.assertEqual(metrics['completed_count'], 2)
        self.assertEqual(metrics['remaining_sessions'], 18)
        self.assertEqual(metrics['avg_duration_min'], 75)
        self.assertIsNotNone(metrics['approx_end_date'])
        self.assertGreater(metrics['approx_end_date'], timezone.localdate())

        # Mark attendance via Admin Attendance Register
        att_resp = client.post(reverse('admin_panel_attendance'), {
            'batch_id': str(batch.batch_id),
            'class_id': str(lc1.class_id),
            f'status_{st1.student_id}': 'present',
            f'minutes_{st1.student_id}': '90',
            f'status_{st2.student_id}': 'absent',
            f'minutes_{st2.student_id}': '0',
        })
        self.assertEqual(att_resp.status_code, 302)

        att1 = Attendance.objects.get(live_class=lc1, student=st1)
        att2 = Attendance.objects.get(live_class=lc1, student=st2)
        self.assertEqual(att1.attendance_status, 'present')
        self.assertEqual(float(att1.attendance_percentage), 100.0)
        self.assertEqual(att2.attendance_status, 'absent')
        self.assertEqual(float(att2.attendance_percentage), 0.0)

        # Verify all Admin Panel pages render HTTP 200
        for url in (
            reverse('admin_panel_dashboard'),
            reverse('admin_panel_batches'),
            reverse('admin_panel_batch_detail', args=[batch.batch_id]),
            reverse('admin_panel_attendance') + f'?batch_id={batch.batch_id}&class_id={lc1.class_id}',
            reverse('admin_panel_courses'),
            reverse('admin_panel_trainers'),
            reverse('admin_panel_students'),
        ):
            self.assertEqual(client.get(url).status_code, 200)

        # Remove a student & verify strength updates
        client.post(reverse('admin_panel_remove_student', args=[batch.batch_id, st2.student_id]))
        batch.refresh_from_db()
        self.assertEqual(batch.total_strength, 1)

        # Logout clears admin session
        client.get(reverse('admin_panel_logout'))
        self.assertNotIn('admin_id', client.session)

    def test_student_lock_time_window_lock_auto_expire_and_next_batch(self):
        trainer = TrainerProfile.objects.create(
            trainer_full_name='Schedule Trainer',
            trainer_username='sched_trainer',
            trainer_password=hash_password('pass123'),
            trainer_mobile='9111222333',
            trainer_email='sched@academy.edu',
            trainer_status='active',
        )
        student = StudentProfile.objects.create(
            student_fullname='Batch Student',
            student_username='sched_student',
            student_email='sched_s@academy.edu',
            student_password=hash_password('pass123'),
        )
        course = CourseCurriculum.objects.create(course_title='Time Slot Course', course_status='published')

        # Use a fixed midday local reference (12:00) so +/- offsets never cross midnight
        tz = timezone.get_current_timezone()
        from datetime import datetime as dt
        now_local = timezone.localtime()

        # Batch 1: In current time window, but ZERO students allocated -> MUST BE LOCKED
        start_now = (now_local - timedelta(minutes=10)).time().replace(second=0, microsecond=0)
        end_now = (now_local + timedelta(minutes=30)).time().replace(second=0, microsecond=0)
        if end_now <= start_now:
            start_now = dt.strptime('00:00', '%H:%M').time()
            end_now = dt.strptime('23:59', '%H:%M').time()

        empty_batch = Batch.objects.create(
            course=course,
            trainer=trainer,
            batch_title='Empty Batch No Students',
            start_time=start_now,
            end_time=end_now,
            batch_days='daily',
            batch_status='on_going',
        )

        slot_empty = evaluate_batch_slot(empty_batch, enrolled_count=0, now_dt=now_local)
        self.assertFalse(slot_empty['can_start'])
        self.assertEqual(slot_empty['slot_status'], 'no_students')

        t_client = Client()
        t_client.post(reverse('trainer_login'), {'username': 'sched_trainer', 'password': 'pass123'})

        # Attempting to POST start_session on batch with 0 students is rejected
        resp_block = t_client.post(reverse('trainer_start_session', args=[empty_batch.batch_id]), {
            'session_title': 'Should Not Start',
        })
        self.assertRedirects(resp_block, reverse('trainer_batch_details', args=[empty_batch.batch_id]))
        self.assertEqual(LiveClass.objects.filter(batch=empty_batch).count(), 0)

        # Batch detail shows Locked button when 0 students
        detail_empty = t_client.get(reverse('trainer_batch_details', args=[empty_batch.batch_id]))
        self.assertContains(detail_empty, 'Launch Locked:')
        self.assertContains(detail_empty, 'No students allocated yet')

        # Batch 2: Has student, but scheduled LATER today (upcoming) -> MUST BE LOCKED until start_time
        # Evaluate with explicit deterministic local reference time 10:00
        ref_10am = timezone.make_aware(dt.combine(now_local.date(), dt.strptime('10:00', '%H:%M').time()), tz)
        future_batch = Batch.objects.create(
            course=course,
            trainer=trainer,
            batch_title='Afternoon Next Batch',
            start_time=dt.strptime('14:00', '%H:%M').time(),
            end_time=dt.strptime('15:00', '%H:%M').time(),
            batch_days='daily',
            batch_status='on_going',
        )
        BatchEnrollment.objects.create(batch=future_batch, student=student, status='active')

        slot_future = evaluate_batch_slot(future_batch, enrolled_count=1, now_dt=ref_10am)
        self.assertFalse(slot_future['can_start'])
        self.assertEqual(slot_future['slot_status'], 'upcoming_today')

        # Once local clock matches 14:15 -> CAN START
        ref_215pm = timezone.make_aware(dt.combine(now_local.date(), dt.strptime('14:15', '%H:%M').time()), tz)
        slot_open = evaluate_batch_slot(future_batch, enrolled_count=1, now_dt=ref_215pm)
        self.assertTrue(slot_open['can_start'])
        self.assertEqual(slot_open['slot_status'], 'in_window')

        # Auto-expire: an active LiveClass whose ending_time has already passed gets auto-completed
        expired_batch = Batch.objects.create(
            course=course,
            trainer=trainer,
            batch_title='Morning Completed Batch',
            start_time=dt.strptime('08:00', '%H:%M').time(),
            end_time=dt.strptime('09:00', '%H:%M').time(),
            batch_days='daily',
            batch_status='on_going',
        )
        BatchEnrollment.objects.create(batch=expired_batch, student=student, status='active')
        expired_lc = LiveClass.objects.create(
            batch=expired_batch,
            session_title='Expired Morning Class',
            meeting_id=uuid.uuid4().hex[:12],
            scheduled_date=now_local.date(),
            starting_time=dt.strptime('08:00', '%H:%M').time(),
            ending_time=dt.strptime('09:00', '%H:%M').time(),
            actual_start_time=timezone.make_aware(dt.combine(now_local.date(), dt.strptime('08:00', '%H:%M').time()), tz),
            created_by=trainer,
            status='active',
        )

        # At 10:00, auto_complete_expired_sessions removes it from active & finalizes attendance
        ended = auto_complete_expired_sessions(now_dt=ref_10am)
        self.assertIn(str(expired_lc.class_id), ended)
        expired_lc.refresh_from_db()
        self.assertEqual(expired_lc.status, 'completed')
        self.assertTrue(Attendance.objects.filter(live_class=expired_lc, student=student).exists())

        # Schedule status API returns JSON cleanly
        api_resp = t_client.get(reverse('trainer_schedule_status'))
        self.assertEqual(api_resp.status_code, 200)
        self.assertIn('active_session_ids', api_resp.json())


class SuperAdminSubscriptionTests(TestCase):
    def test_subscription_plans_superadmin_provisioning_and_admin_wise_metrics(self):
        pub_client = Client()
        sa_client = Client()
        admin_client = Client()
        other_admin_client = Client()

        # 1. Portal page displays all 3 subscription plans (₹1,999, ₹5,999, ₹11,999)
        portal = pub_client.get(reverse('portal_home'))
        self.assertEqual(portal.status_code, 200)
        self.assertContains(portal, '1,999')
        self.assertContains(portal, '5,999')
        self.assertContains(portal, '11,999')

        # 2. Public user submits subscription inquiry form
        sub_resp = pub_client.post(reverse('submit_subscription'), {
            'subscriber_name': 'Apex Tech Academy',
            'mobile': '9876543211',
            'email': 'apex@academy.edu',
            'location': 'Hyderabad',
            'purpose': 'Full Stack Software Training',
            'message': 'Need portal for 5 trainers and 150 students',
            'subscription_type': 'six_month',
        })
        self.assertRedirects(sub_resp, reverse('portal_home'))
        sub_req = SubscriptionRequest.objects.get(email='apex@academy.edu')
        self.assertEqual(sub_req.plan_price, 5999)
        self.assertEqual(sub_req.status, 'pending')

        # 3. Super Admin sets up account via pure session (no django.contrib.auth)
        self.assertRedirects(sa_client.get(reverse('superadmin_dashboard')), reverse('superadmin_login'))
        sa_setup = sa_client.post(reverse('superadmin_login'), {
            'action': 'setup',
            'full_name': 'Master Super Admin',
            'username': 'master_sa',
            'email': 'sa@tifact.edu',
            'password': 'sapassword123',
        })
        self.assertRedirects(sa_setup, reverse('superadmin_dashboard'))
        self.assertIn('superadmin_id', sa_client.session)
        self.assertNotIn('_auth_user_id', sa_client.session)
        self.assertEqual(SuperAdminProfile.objects.count(), 1)

        # 4. Super Admin reviews subscribers and creates Admin account for Apex Tech Academy
        subs_page = sa_client.get(reverse('superadmin_subscribers'))
        self.assertEqual(subs_page.status_code, 200)
        self.assertContains(subs_page, 'Apex Tech Academy')

        create_resp = sa_client.post(reverse('superadmin_create_admin'), {
            'next': 'superadmin_subscribers',
            'request_id': str(sub_req.request_id),
            'admin_fullname': 'Apex Tech Academy',
            'admin_username': 'apex_admin',
            'admin_email': 'apex@academy.edu',
            'admin_mobile': '9876543211',
            'location': 'Hyderabad',
            'admin_password': 'ApexPass@2026',
            'subscription_plan': 'six_month',
        }, follow=True)
        self.assertRedirects(create_resp, reverse('superadmin_subscribers'))

        sub_req.refresh_from_db()
        self.assertEqual(sub_req.status, 'approved')
        apex_admin = AdminProfile.objects.get(admin_username='apex_admin')
        self.assertEqual(apex_admin.subscription_plan, 'six_month')
        self.assertEqual(apex_admin.subscription_price, 5999)
        self.assertEqual(apex_admin.subscription_end_date, timezone.localdate() + timedelta(days=180))

        # Issued credentials card appears right on the redirect response for Super Admin to copy/share
        self.assertContains(create_resp, 'ApexPass@2026')
        self.assertContains(create_resp, 'apex_admin')

        # 5. Subscriber logs into Institute Admin Panel with issued credentials & creates trainers, students, batches
        a_login = admin_client.post(reverse('admin_panel_login'), {
            'username': 'apex_admin',
            'password': 'ApexPass@2026',
        })
        self.assertRedirects(a_login, reverse('admin_panel_dashboard'))

        admin_client.post(reverse('admin_panel_trainers'), {
            'trainer_full_name': 'Apex Trainer 1',
            'trainer_username': 'apex_tr1',
            'trainer_email': 'tr1@apex.edu',
            'trainer_mobile': '9000011111',
            'trainer_password': 'trpass',
        })
        admin_client.post(reverse('admin_panel_students'), {
            'student_fullname': 'Apex Student 1',
            'student_username': 'apex_st1',
            'student_email': 'st1@apex.edu',
            'student_password': 'stpass',
        })
        admin_client.post(reverse('admin_panel_students'), {
            'student_fullname': 'Apex Student 2',
            'student_username': 'apex_st2',
            'student_email': 'st2@apex.edu',
            'student_password': 'stpass',
        })
        tr1 = TrainerProfile.objects.get(trainer_username='apex_tr1')

        # Create 2 batches under apex_admin: 1 live now, 1 completed
        now_local = timezone.localtime()
        admin_client.post(reverse('admin_panel_batches'), {
            'batch_title': 'Apex Live Batch',
            'trainer_id': str(tr1.trainer_id),
            'start_time': '09:00',
            'end_time': '10:00',
            'batch_days': 'daily',
            'total_batch_duration_in_sessions': '30',
            'batch_status': 'on_going',
        })
        admin_client.post(reverse('admin_panel_batches'), {
            'batch_title': 'Apex Completed Batch',
            'trainer_id': str(tr1.trainer_id),
            'start_time': '11:00',
            'end_time': '12:00',
            'batch_days': 'daily',
            'total_batch_duration_in_sessions': '20',
            'batch_status': 'completed',
        })
        live_batch = Batch.objects.get(batch_title='Apex Live Batch')
        LiveClass.objects.create(
            batch=live_batch,
            session_title='Apex Live Now',
            meeting_id=uuid.uuid4().hex[:12],
            scheduled_date=now_local.date(),
            starting_time=(now_local - timedelta(minutes=5)).time().replace(second=0, microsecond=0),
            ending_time=(now_local + timedelta(minutes=55)).time().replace(second=0, microsecond=0),
            actual_start_time=timezone.now(),
            created_by=tr1,
            status='active',
        )

        # 6. Super Admin sees accurate Admin-wise counts
        stats = _build_admin_stats(apex_admin)
        self.assertEqual(stats['trainers_count'], 1)
        self.assertEqual(stats['students_count'], 2)
        self.assertEqual(stats['total_batches'], 2)
        self.assertEqual(stats['live_batches_count'], 1)
        self.assertEqual(stats['completed_batches_count'], 1)

        sa_dash = sa_client.get(reverse('superadmin_dashboard'))
        self.assertEqual(sa_dash.status_code, 200)
        self.assertContains(sa_dash, 'Apex Tech Academy')
        self.assertContains(sa_dash, '6-Month Plan')

        sa_detail = sa_client.get(reverse('superadmin_admin_detail', args=[apex_admin.admin_id]))
        self.assertEqual(sa_detail.status_code, 200)
        self.assertContains(sa_detail, 'Apex Live Batch')
        self.assertContains(sa_detail, 'Apex Completed Batch')

        # 6b. Verify automatic created_by_admin inheritance on LiveClass & Assignment
        lc_obj = LiveClass.objects.get(session_title='Apex Live Now')
        self.assertEqual(lc_obj.created_by_admin_id, apex_admin.admin_id)
        task_obj = Assignment.objects.create(
            batch=live_batch,
            assignment_title='Apex Task 1',
            question='Solve task',
            total_marks=100,
            due_date=timezone.now() + timedelta(days=5),
            is_published=True,
            created_by=tr1,
        )
        self.assertEqual(task_obj.created_by_admin_id, apex_admin.admin_id)

        # 6c. Super Admin Global Search for a Trainer returns full trainer + owning Admin info
        search_resp = sa_client.get(reverse('superadmin_search'), {'q': 'Apex Trainer 1', 'category': 'trainers'})
        self.assertEqual(search_resp.status_code, 200)
        self.assertContains(search_resp, 'Apex Trainer 1')
        self.assertContains(search_resp, 'Apex Tech Academy')
        self.assertContains(search_resp, '@apex_admin')
        self.assertContains(search_resp, 'Apex Live Batch')

        # Full directory search (all categories) renders cleanly
        all_search = sa_client.get(reverse('superadmin_search'), {'q': 'Apex', 'category': 'all'})
        self.assertEqual(all_search.status_code, 200)
        self.assertContains(all_search, 'Apex Task 1')

        # 7. Multi-tenant isolation: another Admin cannot see Apex's data
        other_admin = AdminProfile.objects.create(
            admin_fullname='Beta Academy',
            admin_username='beta_admin',
            admin_email='beta@academy.edu',
            admin_password=hash_password('BetaPass@1'),
            subscription_plan='monthly',
            subscription_start_date=timezone.localdate(),
            subscription_end_date=timezone.localdate() + timedelta(days=30),
            is_active=True,
        )
        other_admin_client.post(reverse('admin_panel_login'), {
            'username': 'beta_admin',
            'password': 'BetaPass@1',
        })
        beta_dash = other_admin_client.get(reverse('admin_panel_dashboard'))
        self.assertNotContains(beta_dash, 'Apex Live Batch')
        self.assertEqual(other_admin_client.get(reverse('admin_panel_batch_detail', args=[live_batch.batch_id])).status_code, 404)

        # 8. Expired subscription admin cannot log in
        other_admin.subscription_end_date = timezone.localdate() - timedelta(days=1)
        other_admin.save()
        exp_client = Client()
        exp_resp = exp_client.post(reverse('admin_panel_login'), {
            'username': 'beta_admin',
            'password': 'BetaPass@1',
        })
        self.assertEqual(exp_resp.status_code, 200)
        self.assertContains(exp_resp, 'expired')
        self.assertNotIn('admin_id', exp_client.session)

        # 9. Super Admin resets Admin password & pasted whitespace in password still logs in cleanly
        reset_resp = sa_client.post(
            reverse('superadmin_update_subscription', args=[apex_admin.admin_id]),
            {'action': 'reset_password', 'new_password': 'NewApexPass@99'},
            follow=True,
        )
        self.assertRedirects(reset_resp, reverse('superadmin_admin_detail', args=[apex_admin.admin_id]))
        self.assertContains(reset_resp, 'NewApexPass@99')

        fresh_admin_client = Client()
        login_ws_resp = fresh_admin_client.post(reverse('admin_panel_login'), {
            'username': 'apex_admin',
            'password': ' NewApexPass@99 ',
        })
        self.assertRedirects(login_ws_resp, reverse('admin_panel_dashboard'))
        self.assertEqual(fresh_admin_client.session.get('admin_username'), 'apex_admin')

    def test_subscription_expiry_auto_deactivation_cascade_and_reactivation_flow(self):
        sa = SuperAdminProfile.objects.create(
            full_name='Lifecycle Super Admin',
            username='life_super',
            email='life@super.edu',
            password=hash_password('Super@123'),
            is_active=True,
        )
        today = timezone.localdate()
        inst_admin = AdminProfile.objects.create(
            admin_fullname='Orbit Coding Academy',
            admin_username='orbit_admin',
            admin_email='orbit@academy.edu',
            admin_mobile='9888777666',
            admin_password=hash_password('Orbit@123'),
            subscription_plan='monthly',
            subscription_start_date=today - timedelta(days=20),
            subscription_end_date=today + timedelta(days=10),
            is_active=True,
        )
        trainer = TrainerProfile.objects.create(
            trainer_full_name='Orbit Trainer',
            trainer_username='orbit_trainer',
            trainer_email='tr@orbit.edu',
            trainer_mobile='9888777601',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            is_active=True,
            created_by_admin=inst_admin,
        )
        student = StudentProfile.objects.create(
            student_fullname='Orbit Student',
            student_username='orbit_student',
            student_email='st@orbit.edu',
            student_password=hash_password('Stud@123'),
            is_active=True,
            created_by_admin=inst_admin,
        )

        # 1. All 3 roles log in cleanly while subscription is active
        a_client, t_client, s_client = Client(), Client(), Client()
        self.assertRedirects(
            a_client.post(reverse('admin_panel_login'), {'username': 'orbit_admin', 'password': 'Orbit@123'}),
            reverse('admin_panel_dashboard'),
        )
        self.assertRedirects(
            t_client.post(reverse('trainer_login'), {'username': 'orbit_trainer', 'password': 'Train@123'}),
            reverse('trainer_dashboard'),
        )
        self.assertRedirects(
            s_client.post(reverse('student_login'), {'username': 'orbit_student', 'password': 'Stud@123'}),
            reverse('student_dashboard'),
        )

        # 2. Simulate subscription end date completing (bypassing .save() using .update() like wall-clock time passing)
        AdminProfile.objects.filter(admin_id=inst_admin.admin_id).update(
            subscription_end_date=today - timedelta(days=1)
        )

        # Enforcement automatically sets Admin.is_active=False and cascades deactivation to Trainers & Students
        newly_deactivated = enforce_expired_subscriptions()
        self.assertEqual(newly_deactivated, 1)

        inst_admin.refresh_from_db()
        trainer.refresh_from_db()
        student.refresh_from_db()
        self.assertFalse(inst_admin.is_active)
        self.assertFalse(trainer.is_active)
        self.assertEqual(trainer.trainer_status, 'inactive')
        self.assertFalse(student.is_active)

        # 3. Existing active sessions for Admin, Trainer, and Student are automatically kicked out
        self.assertRedirects(a_client.get(reverse('admin_panel_dashboard')), reverse('admin_panel_login'))
        self.assertRedirects(t_client.get(reverse('trainer_dashboard')), reverse('trainer_login'))
        self.assertRedirects(s_client.get(reverse('student_dashboard')), reverse('student_login'))

        # 4. Fresh login attempts for Admin, Trainer, and Student are all blocked;
        #    Admin login shows all 3 subscription plan cards with Previous Subscription highlighted & confirmation modal
        a_fail = Client().post(reverse('admin_panel_login'), {'username': 'orbit_admin', 'password': 'Orbit@123'})
        self.assertEqual(a_fail.status_code, 200)
        self.assertContains(a_fail, 'Activate Existing Subscription Plan')
        self.assertContains(a_fail, 'Monthly Plan')
        self.assertContains(a_fail, '6-Month Plan')
        self.assertContains(a_fail, 'Yearly Plan')
        self.assertContains(a_fail, 'Previous Subscription')
        self.assertContains(a_fail, 'Activate Previous Plan Again')
        self.assertContains(a_fail, 'Are you sure you want to activate?')
        t_fail = Client().post(reverse('trainer_login'), {'username': 'orbit_trainer', 'password': 'Train@123'})
        self.assertEqual(t_fail.status_code, 200)
        self.assertContains(t_fail, 'automatically deactivated')
        s_fail = Client().post(reverse('student_login'), {'username': 'orbit_student', 'password': 'Stud@123'})
        self.assertEqual(s_fail.status_code, 200)
        self.assertContains(s_fail, 'automatically deactivated')

        # 5. Trainers & Students cannot be forced active while their Admin is deactivated
        trainer.trainer_status = 'active'
        trainer.is_active = True
        trainer.save()
        student.is_active = True
        student.save()
        trainer.refresh_from_db()
        student.refresh_from_db()
        self.assertFalse(trainer.is_active)
        self.assertEqual(trainer.trainer_status, 'inactive')
        self.assertFalse(student.is_active)

        # 6. Deactivated Admin raises a reactivation request for their existing subscription plan
        react_resp = Client().post(reverse('admin_request_reactivation'), {
            'identifier': 'orbit_admin',
            'requested_plan': 'monthly',
            'mobile': '9888777666',
            'message': 'Please activate our existing Monthly plan again',
            'next': 'admin_panel_login',
        })
        self.assertRedirects(react_resp, reverse('admin_panel_login'))
        req_obj = SubscriptionReactivationRequest.objects.get(admin_profile=inst_admin, status='pending')
        self.assertEqual(req_obj.requested_plan, 'monthly')

        # 7. Super Admin views Deactivated Subscriptions page & sees both the deactivated admin AND reactivation request
        sa_client = Client()
        sa_client.post(reverse('superadmin_login'), {'action': 'login', 'username': 'life_super', 'password': 'Super@123'})
        deact_page = sa_client.get(reverse('superadmin_deactivated_subscriptions'))
        self.assertEqual(deact_page.status_code, 200)
        self.assertContains(deact_page, 'Orbit Coding Academy')
        self.assertContains(deact_page, 'Please activate our existing Monthly plan again')

        # Admin Detail page locks Activate button while expired & shows disabled deactivated buttons for trainers/students
        detail_locked = sa_client.get(reverse('superadmin_admin_detail', args=[inst_admin.admin_id]))
        self.assertContains(detail_locked, 'Activate Locked (Expired)')
        self.assertContains(detail_locked, 'Pending Subscription Reactivation Request')

        # 8. Super Admin approves reactivation request -> Admin, Trainer, and Student all reactivate automatically!
        approve_resp = sa_client.post(
            reverse('superadmin_approve_reactivation', args=[req_obj.reactivation_id]),
            {'requested_plan': 'six_month', 'next': 'superadmin_deactivated_subscriptions'},
        )
        self.assertRedirects(approve_resp, reverse('superadmin_deactivated_subscriptions'))

        inst_admin.refresh_from_db()
        trainer.refresh_from_db()
        student.refresh_from_db()
        req_obj.refresh_from_db()

        self.assertTrue(inst_admin.is_active)
        self.assertEqual(inst_admin.subscription_plan, 'six_month')
        self.assertEqual(inst_admin.subscription_end_date, today + timedelta(days=180))
        self.assertTrue(trainer.is_active)
        self.assertEqual(trainer.trainer_status, 'active')
        self.assertTrue(student.is_active)
        self.assertEqual(req_obj.status, 'approved')

        # 9. Admin, Trainer, and Student can all log in again seamlessly
        self.assertRedirects(
            Client().post(reverse('admin_panel_login'), {'username': 'orbit_admin', 'password': 'Orbit@123'}),
            reverse('admin_panel_dashboard'),
        )
        self.assertRedirects(
            Client().post(reverse('trainer_login'), {'username': 'orbit_trainer', 'password': 'Train@123'}),
            reverse('trainer_dashboard'),
        )
        self.assertRedirects(
            Client().post(reverse('student_login'), {'username': 'orbit_student', 'password': 'Stud@123'}),
            reverse('student_dashboard'),
        )

        # 10. Manual Super Admin toggle_active deactivation also cascades to Trainers & Students and back
        sa_client.post(
            reverse('superadmin_update_subscription', args=[inst_admin.admin_id]),
            {'action': 'toggle_active'},
        )
        inst_admin.refresh_from_db()
        trainer.refresh_from_db()
        student.refresh_from_db()
        self.assertFalse(inst_admin.is_active)
        self.assertFalse(trainer.is_active)
        self.assertFalse(student.is_active)

        sa_client.post(
            reverse('superadmin_update_subscription', args=[inst_admin.admin_id]),
            {'action': 'toggle_active'},
        )
        inst_admin.refresh_from_db()
        trainer.refresh_from_db()
        student.refresh_from_db()
        self.assertTrue(inst_admin.is_active)
        self.assertTrue(trainer.is_active)
        self.assertTrue(student.is_active)

    def test_institute_name_and_logo_branding_across_admin_trainer_and_student_panels(self):
        import base64
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        # Minimal valid 1x1 PNG
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII='
        )

        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                today = timezone.localdate()
                admin_a = AdminProfile.objects.create(
                    admin_fullname='Owner A',
                    admin_username='brand_admin_a',
                    admin_email='brand_a@inst.edu',
                    admin_password=hash_password('Brand@123'),
                    subscription_plan='yearly',
                    subscription_start_date=today,
                    subscription_end_date=today + timedelta(days=365),
                    is_active=True,
                )
                admin_b = AdminProfile.objects.create(
                    admin_fullname='Owner B',
                    institute_name='Beta Science School',
                    admin_username='brand_admin_b',
                    admin_email='brand_b@inst.edu',
                    admin_password=hash_password('Brand@123'),
                    subscription_plan='monthly',
                    subscription_start_date=today,
                    subscription_end_date=today + timedelta(days=30),
                    is_active=True,
                )
                trainer_a = TrainerProfile.objects.create(
                    trainer_full_name='Trainer A',
                    trainer_username='brand_tr_a',
                    trainer_email='tr_a@inst.edu',
                    trainer_mobile='9777666501',
                    trainer_password=hash_password('Train@123'),
                    trainer_status='active',
                    created_by_admin=admin_a,
                )
                student_a = StudentProfile.objects.create(
                    student_fullname='Student A',
                    student_username='brand_st_a',
                    student_email='st_a@inst.edu',
                    student_password=hash_password('Stud@123'),
                    created_by_admin=admin_a,
                )
                student_b = StudentProfile.objects.create(
                    student_fullname='Student B',
                    student_username='brand_st_b',
                    student_email='st_b@inst.edu',
                    student_password=hash_password('Stud@123'),
                    created_by_admin=admin_b,
                )

                # Admin A logs in and sets Institute Name & Logo
                a_client = Client()
                a_client.post(reverse('admin_panel_login'), {'username': 'brand_admin_a', 'password': 'Brand@123'})
                logo_file = SimpleUploadedFile('tifact_logo.png', png_bytes, content_type='image/png')
                resp = a_client.post(
                    reverse('admin_panel_branding'),
                    {
                        'action': 'save',
                        'institute_name': 'Tifact Quantum Academy',
                        'institute_logo': logo_file,
                    },
                )
                self.assertRedirects(resp, reverse('admin_panel_branding'))

                admin_a.refresh_from_db()
                self.assertEqual(admin_a.institute_name, 'Tifact Quantum Academy')
                self.assertTrue(bool(admin_a.institute_logo))
                logo_url = admin_a.institute_logo.url

                # Admin Dashboard displays "<Institute Name> Admin Panel" + Logo
                a_dash = a_client.get(reverse('admin_panel_dashboard'))
                self.assertEqual(a_dash.status_code, 200)
                self.assertContains(a_dash, 'Tifact Quantum Academy Admin Panel')
                self.assertContains(a_dash, logo_url)

                # Trainer A Dashboard displays Institute Name + Institute A Logo
                t_client = Client()
                t_client.post(reverse('trainer_login'), {'username': 'brand_tr_a', 'password': 'Train@123'})
                t_dash = t_client.get(reverse('trainer_dashboard'))
                self.assertEqual(t_dash.status_code, 200)
                self.assertContains(t_dash, 'Tifact Quantum Academy')
                self.assertContains(t_dash, logo_url)

                # Student A Dashboard displays Institute Name + Institute A Logo
                s_client = Client()
                s_client.post(reverse('student_login'), {'username': 'brand_st_a', 'password': 'Stud@123'})
                s_dash = s_client.get(reverse('student_dashboard'))
                self.assertEqual(s_dash.status_code, 200)
                self.assertContains(s_dash, 'Tifact Quantum Academy')
                self.assertContains(s_dash, logo_url)

                # Student B (under Admin B) sees Beta Science School and NOT Institute A's logo
                sb_client = Client()
                sb_client.post(reverse('student_login'), {'username': 'brand_st_b', 'password': 'Stud@123'})
                sb_dash = sb_client.get(reverse('student_dashboard'))
                self.assertEqual(sb_dash.status_code, 200)
                self.assertContains(sb_dash, 'Beta Science School')
                self.assertNotContains(sb_dash, logo_url)

    def test_trainer_students_filters_separation_and_batch_wise_leaderboard(self):
        from datetime import time as dt_time
        from decimal import Decimal

        today = timezone.localdate()
        admin_prof = AdminProfile.objects.create(
            admin_fullname='Board Admin',
            admin_username='board_admin',
            admin_email='board@inst.edu',
            admin_password=hash_password('Board@123'),
            subscription_plan='yearly',
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=365),
            is_active=True,
        )
        trainer = TrainerProfile.objects.create(
            trainer_full_name='Board Trainer',
            trainer_username='board_trainer',
            trainer_email='btr@inst.edu',
            trainer_mobile='9666555444',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=admin_prof,
        )
        course = CourseCurriculum.objects.create(
            course_title='Full Stack Mastery',
            course_status='published',
            created_by_admin=admin_prof,
        )
        ongoing_batch = Batch.objects.create(
            course=course,
            trainer=trainer,
            batch_title='Django Morning Batch',
            start_time=dt_time(9, 0),
            end_time=dt_time(10, 0),
            batch_days='mon_fri',
            total_batch_duration_in_sessions=30,
            batch_status='on_going',
            created_by_admin=admin_prof,
        )
        completed_batch = Batch.objects.create(
            course=course,
            trainer=trainer,
            batch_title='Python Alumni Batch',
            start_time=dt_time(18, 0),
            end_time=dt_time(19, 30),
            batch_days='daily',
            total_batch_duration_in_sessions=20,
            batch_status='completed',
            created_by_admin=admin_prof,
        )

        st_top = StudentProfile.objects.create(
            student_fullname='Ananya Topper',
            student_username='ananya_top',
            student_email='ananya@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_prof,
        )
        st_mid = StudentProfile.objects.create(
            student_fullname='Vikram Learner',
            student_username='vikram_mid',
            student_email='vikram@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_prof,
        )
        st_alumni = StudentProfile.objects.create(
            student_fullname='Kiran Alumni',
            student_username='kiran_alum',
            student_email='kiran@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_prof,
        )

        BatchEnrollment.objects.create(batch=ongoing_batch, student=st_top, status='active')
        BatchEnrollment.objects.create(batch=ongoing_batch, student=st_mid, status='active')
        BatchEnrollment.objects.create(batch=completed_batch, student=st_alumni, status='completed')

        # 1 completed session + 1 graded assignment in ongoing_batch
        lc = LiveClass.objects.create(
            batch=ongoing_batch,
            session_title='Session 1',
            meeting_id=uuid.uuid4().hex[:12],
            scheduled_date=today - timedelta(days=1),
            starting_time=dt_time(9, 0),
            ending_time=dt_time(10, 0),
            created_by=trainer,
            status='completed',
        )
        Attendance.objects.create(
            live_class=lc,
            student=st_top,
            attendance_status='present',
            total_attended_minutes=60,
            attendance_percentage=Decimal('100.00'),
        )
        Attendance.objects.create(
            live_class=lc,
            student=st_mid,
            attendance_status='partial',
            total_attended_minutes=30,
            attendance_percentage=Decimal('50.00'),
        )

        assign = Assignment.objects.create(
            batch=ongoing_batch,
            assignment_title='REST API Project',
            question='Build API',
            total_marks=100,
            due_date=timezone.now() + timedelta(days=3),
            is_published=True,
            created_by=trainer,
        )
        AssignmentSubmission.objects.create(
            assignment=assign,
            student=st_top,
            marks_obtained=Decimal('92.00'),
            grade='A+',
            submitted_status='evaluated',
        )
        AssignmentSubmission.objects.create(
            assignment=assign,
            student=st_mid,
            marks_obtained=Decimal('60.00'),
            grade='C',
            submitted_status='evaluated',
        )

        t_client = Client()
        t_client.post(reverse('trainer_login'), {'username': 'board_trainer', 'password': 'Train@123'})
        resp = t_client.get(reverse('trainer_students'))
        self.assertEqual(resp.status_code, 200)

        # Verify On-Going vs Completed separation in context
        ongoing_rows = resp.context['ongoing_student_rows']
        completed_rows = resp.context['completed_student_rows']
        self.assertEqual(len(ongoing_rows), 2)
        self.assertEqual(len(completed_rows), 1)
        self.assertEqual(completed_rows[0]['student'].student_username, 'kiran_alum')

        # Verify Batch-Wise Student Board ranking: Ananya (96.0%) #1 ahead of Vikram (55.0%) #2
        self.assertEqual(ongoing_rows[0]['student'].student_username, 'ananya_top')
        self.assertEqual(ongoing_rows[0]['batch_rank'], 1)
        self.assertEqual(ongoing_rows[0]['overall_score'], 96.0)
        self.assertEqual(ongoing_rows[1]['student'].student_username, 'vikram_mid')
        self.assertEqual(ongoing_rows[1]['batch_rank'], 2)
        self.assertEqual(ongoing_rows[1]['overall_score'], 55.0)

        # Verify template renders Student Board, separated sections, and combinational search fields
        self.assertContains(resp, 'Batch-Wise Top Students Board')
        self.assertContains(resp, 'On-Going Batch Students (2)')
        self.assertContains(resp, 'Completed Batch Students (1)')
        self.assertContains(resp, 'All Batch Timings')
        self.assertContains(resp, 'Ananya Topper')
        self.assertContains(resp, 'Kiran Alumni')
        self.assertContains(resp, 'Top Performer')

    def test_complete_examination_workflow_admin_trainer_student_and_analytics(self):
        from admin_meet.exam_utils import ensure_default_exam_catalog
        from admin_meet.models import ActivatedTopic, BatchSubCourse, MCQQuestion, StudentTopicAttempt, SubCourse, Topic

        # 1. Seed default Subcourses, Topics & 50 MCQs per topic
        ensure_default_exam_catalog()
        html_sc = SubCourse.objects.get(name='HTML', created_by_admin__isnull=True)
        py_sc = SubCourse.objects.get(name='Python', created_by_admin__isnull=True)
        mysql_sc = SubCourse.objects.get(name='MySQL', created_by_admin__isnull=True)
        html_topics = list(Topic.objects.filter(subcourse=html_sc).order_by('order'))
        self.assertEqual(len(html_topics), 3)
        self.assertEqual(MCQQuestion.objects.filter(topic=html_topics[0]).count(), 50)

        today = timezone.localdate()
        admin_prof = AdminProfile.objects.create(
            admin_fullname='Exam Institute Admin',
            admin_username='exam_admin',
            admin_email='exam_admin@inst.edu',
            admin_password=hash_password('Exam@123'),
            subscription_plan='yearly',
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=365),
            is_active=True,
        )
        trainer = TrainerProfile.objects.create(
            trainer_full_name='Exam Trainer',
            trainer_username='exam_trainer',
            trainer_email='etr@inst.edu',
            trainer_mobile='9555444333',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=admin_prof,
        )
        st1 = StudentProfile.objects.create(
            student_fullname='Meera Top',
            student_username='meera_top',
            student_email='meera@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_prof,
        )
        st2 = StudentProfile.objects.create(
            student_fullname='Rohan Low',
            student_username='rohan_low',
            student_email='rohan@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_prof,
        )

        # 2. Admin creates a batch and maps HTML & Python subcourses (NOT MySQL)
        a_client = Client()
        a_client.post(reverse('admin_panel_login'), {'username': 'exam_admin', 'password': 'Exam@123'})
        create_resp = a_client.post(reverse('admin_panel_batches'), {
            'batch_title': 'Web Dev Exam Batch',
            'trainer_id': str(trainer.trainer_id),
            'new_course_title': 'Full Stack Web',
            'start_time': '10:00',
            'end_time': '11:30',
            'batch_days': 'mon_fri',
            'total_batch_duration_in_sessions': '30',
            'batch_status': 'on_going',
            'subcourse_ids': [str(html_sc.subcourse_id), str(py_sc.subcourse_id)],
        })
        self.assertEqual(create_resp.status_code, 302)
        batch = Batch.objects.get(batch_title='Web Dev Exam Batch')
        self.assertEqual(BatchSubCourse.objects.filter(batch=batch).count(), 2)
        BatchEnrollment.objects.create(batch=batch, student=st1, status='active')
        BatchEnrollment.objects.create(batch=batch, student=st2, status='active')

        # 3. Trainer views Examination tab -> sees ONLY HTML and Python, NOT MySQL
        t_client = Client()
        t_client.post(reverse('trainer_login'), {'username': 'exam_trainer', 'password': 'Train@123'})
        exam_page = t_client.get(reverse('trainer_examination'), {'batch_id': str(batch.batch_id), 'subcourse_id': str(html_sc.subcourse_id)})
        self.assertEqual(exam_page.status_code, 200)
        self.assertContains(exam_page, 'HTML')
        self.assertContains(exam_page, 'Python')
        self.assertNotContains(exam_page, 'MySQL')

        # 4. Trainer activates Topic 1 under HTML
        bs_html = BatchSubCourse.objects.get(batch=batch, subcourse=html_sc)
        act_resp = t_client.post(reverse('trainer_activate_topics'), {
            'batch_id': str(batch.batch_id),
            'batch_subcourse_id': str(bs_html.batch_subcourse_id),
            'topic_ids': [str(html_topics[0].topic_id)],
        })
        self.assertEqual(act_resp.status_code, 302)
        act1 = ActivatedTopic.objects.get(batch=batch, topic=html_topics[0])
        bs_html.refresh_from_db()
        self.assertFalse(bs_html.is_completed)  # 1 of 3 activated

        # Activated topic is no longer in available_topics (cannot be re-selected) & appears in Trainer Batch Details
        exam_after_1 = t_client.get(reverse('trainer_examination'), {'batch_id': str(batch.batch_id), 'subcourse_id': str(html_sc.subcourse_id)})
        self.assertEqual(len(exam_after_1.context['available_topics']), 2)
        from django.utils.html import escape as html_escape
        t_batch_page = t_client.get(reverse('trainer_batch_details', args=[batch.batch_id]))
        self.assertContains(t_batch_page, 'Completed Topics (1)')
        self.assertContains(t_batch_page, html_escape(html_topics[0].title))

        # 5. Student 1 opens Examination tab -> defaults to Pending filter & sees Topic 1 with 15 MCQs
        s1_client = Client()
        s1_client.post(reverse('student_login'), {'username': 'meera_top', 'password': 'Stud@123'})
        s1_exam_list = s1_client.get(reverse('student_examination'))
        self.assertEqual(s1_exam_list.status_code, 200)
        self.assertEqual(s1_exam_list.context['status_filter'], 'pending')
        self.assertContains(s1_exam_list, html_escape(html_topics[0].title))

        quiz_page = s1_client.get(reverse('student_take_exam', args=[act1.activation_id]))
        self.assertEqual(quiz_page.status_code, 200)
        questions = quiz_page.context['questions']
        self.assertEqual(len(questions), 15)

        # Student 1 answers 13/15 correctly (86.67%)
        s1_post = {}
        for i, q in enumerate(questions):
            if i < 13:
                s1_post[f'q_{q.question_id}'] = q.correct_option
            else:
                wrong = 'B' if q.correct_option != 'B' else 'A'
                s1_post[f'q_{q.question_id}'] = wrong
        sub1 = s1_client.post(reverse('student_take_exam', args=[act1.activation_id]), s1_post)
        self.assertRedirects(sub1, reverse('student_take_exam', args=[act1.activation_id]))

        att1 = StudentTopicAttempt.objects.get(activated_topic=act1, student=st1)
        self.assertEqual(att1.marks_obtained, 13)
        self.assertEqual(att1.correct_answers, 13)
        self.assertEqual(att1.incorrect_answers, 2)
        self.assertEqual(att1.attempted_questions, 15)
        self.assertAlmostEqual(float(att1.percentage), 86.67, places=1)

        # Student 2 answers 5/15 correctly (33.33%)
        s2_client = Client()
        s2_client.post(reverse('student_login'), {'username': 'rohan_low', 'password': 'Stud@123'})
        s2_post = {}
        for i, q in enumerate(questions):
            if i < 5:
                s2_post[f'q_{q.question_id}'] = q.correct_option
            else:
                wrong = 'D' if q.correct_option != 'D' else 'C'
                s2_post[f'q_{q.question_id}'] = wrong
        s2_client.post(reverse('student_take_exam', args=[act1.activation_id]), s2_post)

        # Verify Student 1 Pending/Completed/All filters & Individual Performance Report
        self.assertEqual(len(s1_client.get(reverse('student_examination'), {'status': 'pending'}).context['displayed_rows']), 0)
        self.assertEqual(len(s1_client.get(reverse('student_examination'), {'status': 'completed'}).context['displayed_rows']), 1)
        self.assertEqual(len(s1_client.get(reverse('student_examination'), {'status': 'all'}).context['displayed_rows']), 1)

        s1_perf = s1_client.get(reverse('student_exam_performance'))
        self.assertEqual(s1_perf.status_code, 200)
        self.assertContains(s1_perf, '86.7%')
        self.assertContains(s1_perf, 'HTML')

        # 6. Trainer multi-activates remaining 2 HTML topics -> HTML auto-marked Completed across Admin, Trainer & Student!
        t_client.post(reverse('trainer_activate_topics'), {
            'batch_id': str(batch.batch_id),
            'batch_subcourse_id': str(bs_html.batch_subcourse_id),
            'topic_ids': [str(html_topics[1].topic_id), str(html_topics[2].topic_id)],
        })
        bs_html.refresh_from_db()
        self.assertTrue(bs_html.is_completed)
        self.assertIsNotNone(bs_html.completed_at)

        # Visible as Completed in Admin, Trainer, and Student panels
        a_detail = a_client.get(reverse('admin_panel_batch_detail', args=[batch.batch_id]))
        self.assertContains(a_detail, '1 of 2 subcourse(s) completed')
        s1_batch = s1_client.get(reverse('student_batch_details', args=[batch.batch_id]))
        self.assertContains(s1_batch, '1/2 subcourse(s) completed')

        # 7. Trainer Performance Dashboard (Topic-Wise, Subcourse-Wise, Batch-Wise)
        tp = t_client.get(reverse('trainer_exam_performance'), {'tab': 'topic', 'batch_id': str(batch.batch_id)})
        self.assertEqual(tp.status_code, 200)
        self.assertContains(tp, 'Meera Top')
        self.assertContains(tp, 'Top Performer')

        scp = t_client.get(reverse('trainer_exam_performance'), {'tab': 'subcourse', 'batch_id': str(batch.batch_id)})
        self.assertEqual(scp.status_code, 200)
        self.assertContains(scp, 'Best-Performing Students')
        self.assertContains(scp, 'Low-Performing')
        self.assertContains(scp, 'Rohan Low')

        bp = t_client.get(reverse('trainer_exam_performance'), {'tab': 'batch', 'batch_id': str(batch.batch_id)})
        self.assertEqual(bp.status_code, 200)
        self.assertContains(bp, 'Subcourse-Wise Comparison')
        self.assertContains(bp, 'Topic-Wise Comparison')
        self.assertContains(bp, 'Batch-Level Examination Ranking')

    def test_rag_ai_assistance_admin_trainer_student_rbac_and_followup_memory(self):
        import json as _json
        from admin_meet.exam_utils import ensure_default_exam_catalog
        from admin_meet.models import (
            AIChatMessage,
            AIChatSession,
            ActivatedTopic,
            BatchSubCourse,
            InstituteAnnouncement,
            StudentTopicAttempt,
            SubCourse,
            Topic,
        )

        ensure_default_exam_catalog()
        today = timezone.localdate()

        # Institute A (primary) & Institute B (tenant isolation control)
        admin_a = AdminProfile.objects.create(
            admin_fullname='Apex Director',
            institute_name='Apex Tech Academy',
            admin_username='rag_admin_a',
            admin_email='director@apex.edu',
            admin_password=hash_password('Admin@123'),
            location='Hyderabad Campus',
            subscription_plan='yearly',
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=365),
            is_active=True,
        )
        admin_b = AdminProfile.objects.create(
            admin_fullname='Rival Director',
            institute_name='Secret Rival Academy',
            admin_username='rag_admin_b',
            admin_email='rival@secret.edu',
            admin_password=hash_password('Admin@123'),
            subscription_plan='yearly',
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=365),
            is_active=True,
        )

        tr_alpha = TrainerProfile.objects.create(
            trainer_full_name='Trainer Alpha',
            trainer_username='rag_tr_alpha',
            trainer_email='alpha@apex.edu',
            trainer_mobile='9888000111',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=admin_a,
        )
        tr_beta = TrainerProfile.objects.create(
            trainer_full_name='Trainer Beta',
            trainer_username='rag_tr_beta',
            trainer_email='beta@apex.edu',
            trainer_mobile='9888000222',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=admin_a,
        )
        tr_rival = TrainerProfile.objects.create(
            trainer_full_name='Rival Trainer',
            trainer_username='rag_tr_rival',
            trainer_email='tr@secret.edu',
            trainer_mobile='9888000999',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=admin_b,
        )

        st_aarav = StudentProfile.objects.create(
            student_fullname='Aarav Top',
            student_username='rag_aarav',
            student_email='aarav@apex.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_a,
        )
        st_diya = StudentProfile.objects.create(
            student_fullname='Diya NeedsHelp',
            student_username='rag_diya',
            student_email='diya@apex.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_a,
        )
        st_kabir = StudentProfile.objects.create(
            student_fullname='Kabir Beta',
            student_username='rag_kabir',
            student_email='kabir@apex.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_a,
        )
        st_rival = StudentProfile.objects.create(
            student_fullname='Rival Student',
            student_username='rag_rival_st',
            student_email='st@secret.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin_b,
        )

        course_fs = CourseCurriculum.objects.create(
            course_title='Full Stack Mastery',
            course_duration='6 Months',
            course_status='published',
            created_by_admin=admin_a,
        )
        course_rival = CourseCurriculum.objects.create(
            course_title='Rival Secret Course',
            course_status='published',
            created_by_admin=admin_b,
        )

        batch_alpha = Batch.objects.create(
            course=course_fs,
            trainer=tr_alpha,
            batch_title='Alpha Full Stack Batch',
            batch_status='on_going',
            created_by_admin=admin_a,
        )
        batch_beta = Batch.objects.create(
            course=course_fs,
            trainer=tr_beta,
            batch_title='Beta Python Batch',
            batch_status='on_going',
            created_by_admin=admin_a,
        )
        batch_rival = Batch.objects.create(
            course=course_rival,
            trainer=tr_rival,
            batch_title='Rival Secret Batch',
            batch_status='on_going',
            created_by_admin=admin_b,
        )

        BatchEnrollment.objects.create(batch=batch_alpha, student=st_aarav, status='active')
        BatchEnrollment.objects.create(batch=batch_alpha, student=st_diya, status='active')
        BatchEnrollment.objects.create(batch=batch_beta, student=st_kabir, status='active')
        BatchEnrollment.objects.create(batch=batch_rival, student=st_rival, status='active')

        # Live sessions: Trainer Alpha = 3, Trainer Beta = 1
        now = timezone.now()
        from datetime import time as _time
        for idx in range(3):
            LiveClass.objects.create(
                batch=batch_alpha,
                created_by=tr_alpha,
                session_title=f'Alpha Session {idx + 1}',
                scheduled_date=today - timedelta(days=idx + 1),
                starting_time=_time(10, 0),
                ending_time=_time(11, 0),
                status='completed',
                actual_start_time=now - timedelta(days=idx + 1, hours=2),
                actual_end_time=now - timedelta(days=idx + 1, hours=1),
            )
        LiveClass.objects.create(
            batch=batch_beta,
            created_by=tr_beta,
            session_title='Beta Session 1',
            scheduled_date=today - timedelta(days=1),
            starting_time=_time(14, 0),
            ending_time=_time(15, 0),
            status='completed',
            actual_start_time=now - timedelta(days=1, hours=2),
            actual_end_time=now - timedelta(days=1, hours=1),
        )

        # Map subcourses & activate exam topics
        html_sc = SubCourse.objects.get(name='HTML')
        python_sc = SubCourse.objects.get(name='Python')
        bs_alpha_html = BatchSubCourse.objects.create(batch=batch_alpha, subcourse=html_sc)
        bs_beta_py = BatchSubCourse.objects.create(batch=batch_beta, subcourse=python_sc)

        html_topics = list(Topic.objects.filter(subcourse=html_sc).order_by('order'))
        py_topics = list(Topic.objects.filter(subcourse=python_sc).order_by('order'))

        act_html_1 = ActivatedTopic.objects.create(
            batch=batch_alpha, batch_subcourse=bs_alpha_html, topic=html_topics[0], activated_by=tr_alpha,
        )
        act_html_2 = ActivatedTopic.objects.create(
            batch=batch_alpha, batch_subcourse=bs_alpha_html, topic=html_topics[1], activated_by=tr_alpha,
        )
        act_py_1 = ActivatedTopic.objects.create(
            batch=batch_beta, batch_subcourse=bs_beta_py, topic=py_topics[0], activated_by=tr_beta,
        )

        # Attempts: Aarav (14/15 & 13/15), Diya (5/15 on topic 1, topic 2 pending), Kabir (12/15)
        StudentTopicAttempt.objects.create(
            activated_topic=act_html_1, student=st_aarav,
            total_questions=15, attempted_questions=15, correct_answers=14, incorrect_answers=1,
            marks_obtained=14, percentage=93.33,
        )
        StudentTopicAttempt.objects.create(
            activated_topic=act_html_2, student=st_aarav,
            total_questions=15, attempted_questions=15, correct_answers=13, incorrect_answers=2,
            marks_obtained=13, percentage=86.67,
        )
        StudentTopicAttempt.objects.create(
            activated_topic=act_html_1, student=st_diya,
            total_questions=15, attempted_questions=15, correct_answers=5, incorrect_answers=10,
            marks_obtained=5, percentage=33.33,
        )
        StudentTopicAttempt.objects.create(
            activated_topic=act_py_1, student=st_kabir,
            total_questions=15, attempted_questions=15, correct_answers=12, incorrect_answers=3,
            marks_obtained=12, percentage=80.0,
        )

        def post_ai(client, url_name, payload):
            return client.post(
                reverse(url_name),
                data=_json.dumps(payload),
                content_type='application/json',
            )

        # --------------------------------------------------
        # 1. ADMIN PANEL AI ASSISTANT + DYNAMIC LIVE UPDATES
        # --------------------------------------------------
        a_client = Client()
        a_client.post(reverse('admin_panel_login'), {'username': 'rag_admin_a', 'password': 'Admin@123'})

        a_page = a_client.get(reverse('admin_panel_ai_assistant'))
        self.assertEqual(a_page.status_code, 200)
        self.assertContains(a_page, 'AI Assistance')
        admin_sess_id = str(a_page.context['ai_active_session'].session_id)

        # Admin publishes a live announcement -> immediately available to RAG
        ann_resp = a_client.post(reverse('admin_panel_ai_announcement'), {
            'action': 'create',
            'title': 'Saturday Career Mock Interviews',
            'category': 'announcement',
            'content': 'Mock interviews with industry mentors every Saturday at 10 AM.',
        })
        self.assertRedirects(ann_resp, reverse('admin_panel_ai_assistant'))
        self.assertTrue(InstituteAnnouncement.objects.filter(admin_profile=admin_a, title='Saturday Career Mock Interviews').exists())

        ov_resp = post_ai(a_client, 'admin_panel_ai_send', {
            'session_id': admin_sess_id,
            'query': 'Give me an institute overview and latest announcements',
        })
        self.assertEqual(ov_resp.status_code, 200)
        ov_data = ov_resp.json()
        self.assertTrue(ov_data['ok'])
        ov_blob = _json.dumps(ov_data)
        self.assertIn('Apex Tech Academy', ov_blob)
        self.assertIn('Saturday Career Mock Interviews', ov_blob)
        self.assertNotIn('Secret Rival Academy', ov_blob)
        self.assertNotIn('Rival Student', ov_blob)

        # Platform/application purpose query returns a clear role-tailored explanation
        app_use_resp = post_ai(a_client, 'admin_panel_ai_send', {
            'session_id': admin_sess_id,
            'query': 'what is the use of this application',
        }).json()
        self.assertTrue(app_use_resp['ok'])
        self.assertEqual(app_use_resp['assistant_message']['intent'], 'platform_about')
        self.assertIn('Ti-fact Meet', app_use_resp['assistant_message']['content'])
        self.assertIn('Live Virtual Classroom', app_use_resp['assistant_message']['content'])
        self.assertTrue(len(app_use_resp['assistant_message']['tables']) >= 1)

        # Admin top students & trainer comparison
        top_resp = post_ai(a_client, 'admin_panel_ai_send', {
            'session_id': admin_sess_id,
            'query': 'Show top 5 students across the institute',
        }).json()
        self.assertTrue(top_resp['ok'])
        self.assertIn('Aarav Top', top_resp['assistant_message']['content'])
        self.assertNotIn('Rival Student', _json.dumps(top_resp))

        tr_cmp = post_ai(a_client, 'admin_panel_ai_send', {
            'session_id': admin_sess_id,
            'query': 'Which trainer has conducted the highest number of sessions?',
        }).json()
        self.assertTrue(tr_cmp['ok'])
        self.assertIn('Trainer Alpha', tr_cmp['assistant_message']['content'])
        self.assertNotIn('Rival Trainer', _json.dumps(tr_cmp))

        # Dynamic live DB update: add a new batch and query immediately
        Batch.objects.create(
            course=course_fs,
            trainer=tr_beta,
            batch_title='Cloud DevOps Live Batch',
            batch_status='started_soon',
            created_by_admin=admin_a,
        )
        dyn_resp = post_ai(a_client, 'admin_panel_ai_send', {
            'session_id': admin_sess_id,
            'query': 'List all batches and completion percentage',
        }).json()
        self.assertTrue(dyn_resp['ok'])
        self.assertIn('Cloud DevOps Live Batch', _json.dumps(dyn_resp))

        # --------------------------------------------------
        # 2. TRAINER PANEL AI ASSISTANT + RBAC + FOLLOW-UP
        # --------------------------------------------------
        t_client = Client()
        t_client.post(reverse('trainer_login'), {'username': 'rag_tr_alpha', 'password': 'Train@123'})

        t_page = t_client.get(reverse('trainer_ai_assistant'))
        self.assertEqual(t_page.status_code, 200)
        trainer_sess_id = str(t_page.context['ai_active_session'].session_id)

        # Cross-user session isolation: Trainer Alpha cannot read Admin A's session
        forbidden_sess = t_client.get(reverse('trainer_ai_get_session', args=[admin_sess_id]))
        self.assertEqual(forbidden_sess.status_code, 404)

        # Low performers in Trainer Alpha's batch -> sees Diya, NEVER sees Kabir Beta or Rival Student
        low_resp = post_ai(t_client, 'trainer_ai_send', {
            'session_id': trainer_sess_id,
            'query': 'Show students scoring below 50% in Alpha Full Stack Batch',
        }).json()
        self.assertTrue(low_resp['ok'])
        low_blob = _json.dumps(low_resp)
        self.assertIn('Diya NeedsHelp', low_blob)
        self.assertNotIn('Kabir Beta', low_blob)
        self.assertNotIn('Rival Student', low_blob)
        self.assertEqual(low_resp['context_memory'].get('batch_title'), 'Alpha Full Stack Batch')

        # Follow-up question inherits Alpha Full Stack Batch from session memory
        fu_resp = post_ai(t_client, 'trainer_ai_send', {
            'session_id': trainer_sess_id,
            'query': 'Who has pending exams in that batch?',
        }).json()
        self.assertTrue(fu_resp['ok'])
        self.assertIn('Diya NeedsHelp', _json.dumps(fu_resp))

        # Trainer's own profile & session count
        own_tr = post_ai(t_client, 'trainer_ai_send', {
            'session_id': trainer_sess_id,
            'query': 'How many sessions have I conducted and my trainer profile?',
        }).json()
        self.assertTrue(own_tr['ok'])
        self.assertIn('Trainer Alpha', own_tr['assistant_message']['content'])
        self.assertIn('3', own_tr['assistant_message']['content'])

        # Trainer Alpha cannot access Kabir Beta (belongs to Trainer Beta's batch)
        unassigned_q = post_ai(t_client, 'trainer_ai_send', {
            'session_id': trainer_sess_id,
            'query': 'Show Kabir Beta performance details',
        }).json()
        self.assertTrue(unassigned_q['ok'])
        self.assertNotIn('kabir@apex.edu', _json.dumps(unassigned_q))

        # --------------------------------------------------
        # 3. STUDENT PANEL AI ASSISTANT + GUIDANCE + PRIVACY
        # --------------------------------------------------
        s_client = Client()
        s_client.post(reverse('student_login'), {'username': 'rag_diya', 'password': 'Stud@123'})

        s_page = s_client.get(reverse('student_ai_assistant'))
        self.assertEqual(s_page.status_code, 200)
        student_sess_id = str(s_page.context['ai_active_session'].session_id)

        # Personalized learning guidance
        guide_resp = post_ai(s_client, 'student_ai_send', {
            'session_id': student_sess_id,
            'query': 'What should I learn next and what are my weak topics?',
        }).json()
        self.assertTrue(guide_resp['ok'])
        self.assertEqual(guide_resp['assistant_message']['intent'], 'student_personal_guidance')
        self.assertTrue(len(guide_resp['assistant_message']['recommendations']) >= 1)
        self.assertIn(html_topics[0].title, _json.dumps(guide_resp))

        # Trainer comparison without leaking private mobile numbers
        st_tr = post_ai(s_client, 'student_ai_send', {
            'session_id': student_sess_id,
            'query': 'Which trainer has conducted the highest number of sessions?',
        }).json()
        self.assertTrue(st_tr['ok'])
        self.assertIn('Trainer Alpha', st_tr['assistant_message']['content'])
        self.assertNotIn('9888000111', _json.dumps(st_tr))

        # Top students leaderboard without leaking another student's private email
        st_top = post_ai(s_client, 'student_ai_send', {
            'session_id': student_sess_id,
            'query': 'Top students across the institute',
        }).json()
        self.assertTrue(st_top['ok'])
        self.assertIn('Aarav Top', _json.dumps(st_top))
        self.assertNotIn('aarav@apex.edu', _json.dumps(st_top))

        # Privacy RBAC: Student asking for another student's email/personal profile is denied
        priv_resp = post_ai(s_client, 'student_ai_send', {
            'session_id': student_sess_id,
            'query': 'Show me Aarav Top email and personal profile',
        }).json()
        self.assertTrue(priv_resp['ok'])
        self.assertNotIn('aarav@apex.edu', _json.dumps(priv_resp))
        self.assertIn('only view your own personal profile', priv_resp['assistant_message']['content'])

        # --------------------------------------------------
        # 4. NEW CHAT & CLEAR CONVERSATION LIFECYCLE
        # --------------------------------------------------
        new_resp = post_ai(s_client, 'student_ai_new_session', {}).json()
        self.assertTrue(new_resp['ok'])
        new_sid = new_resp['session']['id']
        self.assertNotEqual(new_sid, student_sess_id)

        clr_resp = post_ai(s_client, 'student_ai_clear_session', {'session_id': student_sess_id}).json()
        self.assertTrue(clr_resp['ok'])
        self.assertEqual(AIChatMessage.objects.filter(session_id=student_sess_id).count(), 0)
        cleared_sess = AIChatSession.objects.get(session_id=student_sess_id)
        self.assertEqual(cleared_sess.context_memory, {})

    def test_free_trial_subscription_ticket_approval_14_day_expiry_and_cascade_deactivation(self):
        today = timezone.localdate()

        # 1. Public portal shows Free Trial Subscription (14 Days) card alongside paid plans
        pub = Client()
        portal_resp = pub.get(reverse('portal_home'))
        self.assertEqual(portal_resp.status_code, 200)
        self.assertContains(portal_resp, 'Free Trial Subscription')
        self.assertContains(portal_resp, '14 Days')

        # 2. Submitting Free Trial request automatically generates a Free Trial support ticket (#FT-...)
        sub_resp = pub.post(reverse('submit_subscription'), {
            'subscriber_name': 'TrialSpark Academy',
            'mobile': '9111222333',
            'email': 'trial@trialspark.edu',
            'location': 'Bengaluru',
            'purpose': 'Evaluate live classes & exams',
            'subscription_type': 'free_trial',
            'message': 'Requesting 14-day Free Trial activation',
        }, follow=True)
        self.assertEqual(sub_resp.status_code, 200)
        ft_req = SubscriptionRequest.objects.get(email='trial@trialspark.edu')
        self.assertEqual(ft_req.subscription_type, 'free_trial')
        self.assertEqual(ft_req.plan_price, 0)
        self.assertEqual(ft_req.status, 'pending')
        self.assertEqual(ft_req.get_status_display(), 'Pending Approval')
        self.assertTrue(ft_req.ticket_number.startswith('FT-'))
        self.assertContains(sub_resp, ft_req.ticket_number)

        # 3. Super Admin reviews the Free Trial ticket and approves it (14 days from approval date)
        SuperAdminProfile.objects.create(
            full_name='Trial Super Admin',
            username='trial_super',
            email='trial_super@tifact.edu',
            password=hash_password('Super@123'),
            is_active=True,
        )
        sa_client = Client()
        sa_client.post(reverse('superadmin_login'), {
            'action': 'login',
            'username': 'trial_super',
            'password': 'Super@123',
        })
        subs_page = sa_client.get(reverse('superadmin_subscribers'))
        self.assertEqual(subs_page.status_code, 200)
        self.assertContains(subs_page, ft_req.ticket_number)
        self.assertContains(subs_page, 'Pending Approval')

        create_resp = sa_client.post(reverse('superadmin_create_admin'), {
            'request_id': str(ft_req.request_id),
            'admin_fullname': 'TrialSpark Academy',
            'admin_email': 'trial@trialspark.edu',
            'admin_mobile': '9111222333',
            'location': 'Bengaluru',
            'admin_username': 'trialspark_admin',
            'admin_password': 'Trial@123',
            'subscription_plan': 'free_trial',
            'next': 'superadmin_subscribers',
        })
        self.assertRedirects(create_resp, reverse('superadmin_subscribers'))

        ft_req.refresh_from_db()
        self.assertEqual(ft_req.status, 'approved')
        self.assertIsNotNone(ft_req.approved_at)

        trial_admin = AdminProfile.objects.get(admin_username='trialspark_admin')
        self.assertEqual(trial_admin.subscription_plan, 'free_trial')
        self.assertEqual(trial_admin.subscription_price, 0)
        self.assertEqual(trial_admin.subscription_start_date, today)
        self.assertEqual(trial_admin.subscription_end_date, today + timedelta(days=14))
        self.assertEqual(trial_admin.subscription_status, 'active')
        self.assertEqual(trial_admin.effective_subscription_status_display, 'Active')
        self.assertIsNotNone(trial_admin.trial_approved_at)
        self.assertTrue(trial_admin.has_used_free_trial)
        self.assertTrue(trial_admin.is_active)

        # 4. Admin logs in, accesses full features & views Subscription page (activation + expiry dates + Free Trial card)
        a_client = Client()
        self.assertRedirects(
            a_client.post(reverse('admin_panel_login'), {'username': 'trialspark_admin', 'password': 'Trial@123'}),
            reverse('admin_panel_dashboard'),
        )
        dash = a_client.get(reverse('admin_panel_dashboard'))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, '14-Day Free Trial Active')

        sub_page = a_client.get(reverse('admin_panel_subscription'))
        self.assertEqual(sub_page.status_code, 200)
        self.assertFalse(sub_page.context['show_free_trial_card'])
        self.assertContains(sub_page, trial_admin.subscription_start_date.strftime('%b %d, %Y'))
        self.assertContains(sub_page, trial_admin.subscription_end_date.strftime('%b %d, %Y'))

        # Admin also has full access to AI Assistant, Courses, Trainers, Students
        self.assertEqual(a_client.get(reverse('admin_panel_ai_assistant')).status_code, 200)

        # Free Trial is strictly ONE-TIME: Admin cannot request a second Free Trial from Subscription page OR public portal
        blocked_trial_resp = a_client.post(reverse('admin_panel_request_subscription_ticket'), {
            'requested_plan': 'free_trial',
        }, follow=True)
        self.assertEqual(blocked_trial_resp.status_code, 200)
        self.assertContains(blocked_trial_resp, 'only provided one time')
        self.assertFalse(SubscriptionReactivationRequest.objects.filter(
            admin_profile=trial_admin,
            requested_plan='free_trial',
        ).exists())

        dup_portal_trial = pub.post(reverse('submit_subscription'), {
            'subscriber_name': 'TrialSpark Academy',
            'mobile': '9111222333',
            'email': 'trial@trialspark.edu',
            'location': 'Bengaluru',
            'purpose': 'Second free trial attempt',
            'subscription_type': 'free_trial',
        }, follow=True)
        self.assertContains(dup_portal_trial, 'only one time')
        self.assertEqual(SubscriptionRequest.objects.filter(email='trial@trialspark.edu', subscription_type='free_trial').count(), 1)

        # Admin CAN raise a paid plan upgrade ticket from Subscription page
        tkt_resp = a_client.post(reverse('admin_panel_request_subscription_ticket'), {
            'requested_plan': 'monthly',
        }, follow=True)
        self.assertEqual(tkt_resp.status_code, 200)
        upgrade_ticket = SubscriptionReactivationRequest.objects.get(
            admin_profile=trial_admin,
            requested_plan='monthly',
            status='pending',
        )
        self.assertTrue(upgrade_ticket.ticket_number.startswith('TKT-'))
        self.assertEqual(upgrade_ticket.get_status_display(), 'Pending Approval')
        self.assertContains(tkt_resp, upgrade_ticket.ticket_number)

        # Create Trainer and Student under the Free Trial institute -> both can log in during the 14-day period
        trainer = TrainerProfile.objects.create(
            trainer_full_name='Trial Trainer',
            trainer_username='trial_trainer',
            trainer_email='tr@trialspark.edu',
            trainer_mobile='9111222444',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=trial_admin,
        )
        student = StudentProfile.objects.create(
            student_fullname='Trial Student',
            student_username='trial_student',
            student_email='st@trialspark.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=trial_admin,
        )
        self.assertRedirects(
            Client().post(reverse('trainer_login'), {'username': 'trial_trainer', 'password': 'Train@123'}),
            reverse('trainer_dashboard'),
        )
        self.assertRedirects(
            Client().post(reverse('student_login'), {'username': 'trial_student', 'password': 'Stud@123'}),
            reverse('student_dashboard'),
        )

        # 5. Simulate 14-day Free Trial completion -> automatic expiry & institute-wide deactivation
        AdminProfile.objects.filter(admin_id=trial_admin.admin_id).update(
            subscription_start_date=today - timedelta(days=15),
            subscription_end_date=today - timedelta(days=1),
        )
        from admin_meet.subscription_utils import enforce_expired_subscriptions
        newly = enforce_expired_subscriptions()
        self.assertEqual(newly, 1)

        trial_admin.refresh_from_db()
        trainer.refresh_from_db()
        student.refresh_from_db()
        self.assertFalse(trial_admin.is_active)
        self.assertEqual(trial_admin.subscription_status, 'expired')
        self.assertEqual(trial_admin.effective_subscription_status_display, 'Expired')
        self.assertFalse(trainer.is_active)
        self.assertEqual(trainer.trainer_status, 'inactive')
        self.assertFalse(student.is_active)

        # Expired Free Trial Admin login shows ONLY Paid Plans (no Free Trial option) & blocks free_trial reactivation
        expired_login = Client().post(reverse('admin_panel_login'), {
            'username': 'trialspark_admin',
            'password': 'Trial@123',
        })
        self.assertEqual(expired_login.status_code, 200)
        self.assertContains(expired_login, 'Status: Expired')
        self.assertContains(expired_login, 'Upgrade to a Paid Subscription Plan')
        self.assertNotContains(expired_login, 'data-plan-code="free_trial"')

        react_free_blocked = Client().post(reverse('admin_request_reactivation'), {
            'identifier': 'trialspark_admin',
            'requested_plan': 'free_trial',
            'next': 'admin_panel_login',
        }, follow=True)
        self.assertContains(react_free_blocked, 'only provided one time')

        tr_blocked = Client().post(reverse('trainer_login'), {'username': 'trial_trainer', 'password': 'Train@123'})
        self.assertEqual(tr_blocked.status_code, 200)
        self.assertContains(tr_blocked, 'deactivated')

        st_blocked = Client().post(reverse('student_login'), {'username': 'trial_student', 'password': 'Stud@123'})
        self.assertEqual(st_blocked.status_code, 200)
        self.assertContains(st_blocked, 'deactivated')

        # 6. Super Admin approves upgrade to Monthly -> Admin, Trainer & Student automatically reactivate
        sa_client.post(reverse('superadmin_approve_reactivation', args=[upgrade_ticket.reactivation_id]), {
            'requested_plan': 'monthly',
            'next': 'superadmin_deactivated_subscriptions',
        })
        trial_admin.refresh_from_db()
        trainer.refresh_from_db()
        student.refresh_from_db()
        self.assertTrue(trial_admin.is_active)
        self.assertEqual(trial_admin.subscription_status, 'active')
        self.assertEqual(trial_admin.subscription_plan, 'monthly')
        self.assertTrue(trial_admin.has_paid_subscription)
        self.assertFalse(trial_admin.is_eligible_for_free_trial)
        self.assertTrue(trainer.is_active)
        self.assertTrue(student.is_active)

        # 7. Brand-new Admin subscribed directly via a Paid Plan is NEVER eligible for Free Trial
        paid_first_admin = AdminProfile.objects.create(
            admin_fullname='Paid First Institute',
            admin_username='paid_first_admin',
            admin_email='paidfirst@inst.edu',
            admin_mobile='9000111222',
            admin_password=hash_password('Paid@123'),
            subscription_plan='six_month',
            is_active=True,
        )
        self.assertFalse(paid_first_admin.is_eligible_for_free_trial)
        pf_client = Client()
        pf_client.post(reverse('admin_panel_login'), {'username': 'paid_first_admin', 'password': 'Paid@123'})
        pf_sub_page = pf_client.get(reverse('admin_panel_subscription'))
        self.assertFalse(pf_sub_page.context['show_free_trial_card'])
        self.assertNotContains(pf_sub_page, 'value="free_trial"')

        pf_trial_portal = pub.post(reverse('submit_subscription'), {
            'subscriber_name': 'Paid First Institute',
            'mobile': '9000111222',
            'email': 'paidfirst@inst.edu',
            'location': 'Pune',
            'purpose': 'Trying free trial after paid',
            'subscription_type': 'free_trial',
        }, follow=True)
        self.assertContains(pf_trial_portal, 'only available before a paid subscription')
        self.assertFalse(SubscriptionRequest.objects.filter(email='paidfirst@inst.edu', subscription_type='free_trial').exists())

        # Super Admin also cannot switch an existing paid admin to free_trial
        sa_switch = sa_client.post(reverse('superadmin_update_subscription', args=[paid_first_admin.admin_id]), {
            'action': 'renew',
            'subscription_plan': 'free_trial',
        }, follow=True)
        self.assertContains(sa_switch, 'only provided one time before a paid subscription')
        paid_first_admin.refresh_from_db()
        self.assertEqual(paid_first_admin.subscription_plan, 'six_month')

        # Duplicate mobile numbers are NOT allowed for Paid subscriptions or Super Admin creation
        dup_paid_sub = pub.post(reverse('submit_subscription'), {
            'subscriber_name': 'Another Paid Institute',
            'mobile': '9000111222',
            'email': 'another_paid@inst.edu',
            'location': 'Mumbai',
            'purpose': 'Paid subscription with duplicate mobile',
            'subscription_type': 'monthly',
        }, follow=True)
        self.assertContains(dup_paid_sub, 'Duplicate mobile numbers are not allowed')
        self.assertFalse(SubscriptionRequest.objects.filter(email='another_paid@inst.edu').exists())

        sa_dup_mobile = sa_client.post(reverse('superadmin_create_admin'), {
            'admin_fullname': 'Duplicate Mobile Admin',
            'admin_email': 'dupmobile@inst.edu',
            'admin_mobile': '9000111222',
            'location': 'Mumbai',
            'admin_username': 'dup_mobile_admin',
            'admin_password': 'Pass@123',
            'subscription_plan': 'yearly',
            'next': 'superadmin_subscribers',
        }, follow=True)
        self.assertContains(sa_dup_mobile, 'Duplicate mobile numbers are not allowed')
        self.assertFalse(AdminProfile.objects.filter(admin_username='dup_mobile_admin').exists())

        # Paid subscription mobile/email cannot submit a Free Trial request, and duplicate paid email is blocked
        paid_pending = pub.post(reverse('submit_subscription'), {
            'subscriber_name': 'Pending Paid Academy',
            'mobile': '9333444555',
            'email': 'pendingpaid@inst.edu',
            'location': 'Chennai',
            'purpose': 'Paid request first',
            'subscription_type': 'yearly',
        }, follow=True)
        self.assertTrue(SubscriptionRequest.objects.filter(email='pendingpaid@inst.edu', subscription_type='yearly').exists())

        ft_after_paid_mobile = pub.post(reverse('submit_subscription'), {
            'subscriber_name': 'Sneaky Trial',
            'mobile': '9333444555',
            'email': 'brandnew@inst.edu',
            'location': 'Chennai',
            'purpose': 'Trial using paid mobile',
            'subscription_type': 'free_trial',
        }, follow=True)
        self.assertContains(ft_after_paid_mobile, 'only available before a paid subscription')
        self.assertFalse(SubscriptionRequest.objects.filter(email='brandnew@inst.edu').exists())

        dup_paid_email = pub.post(reverse('submit_subscription'), {
            'subscriber_name': 'Dup Email Paid',
            'mobile': '9333444999',
            'email': 'pendingpaid@inst.edu',
            'location': 'Chennai',
            'purpose': 'Duplicate email paid',
            'subscription_type': 'monthly',
        }, follow=True)
        self.assertContains(dup_paid_email, 'Duplicate emails are not allowed')

        # Cross-role unique email check: Trainer & Student cannot reuse an existing Admin/Trainer/Student email
        dup_tr_email = pf_client.post(reverse('admin_panel_trainers'), {
            'trainer_full_name': 'Dup Email Trainer',
            'trainer_username': 'dup_email_tr',
            'trainer_email': 'PAIDFIRST@inst.edu',
            'trainer_mobile': '9555666777',
            'trainer_password': 'Train@123',
        }, follow=True)
        self.assertContains(dup_tr_email, 'already registered as a Institute Admin')
        self.assertFalse(TrainerProfile.objects.filter(trainer_username='dup_email_tr').exists())

        dup_st_email = pf_client.post(reverse('admin_panel_students'), {
            'student_fullname': 'Dup Email Student',
            'student_username': 'dup_email_st',
            'student_email': 'tr@trialspark.edu',
            'student_password': 'Stud@123',
        }, follow=True)
        self.assertContains(dup_st_email, 'already registered as a Trainer')
        self.assertFalse(StudentProfile.objects.filter(student_username='dup_email_st').exists())

        # Super Admin views Admin contact info & modifies Admin profile/contact details with uniqueness checks
        sa_dash = sa_client.get(reverse('superadmin_dashboard'))
        self.assertEqual(sa_dash.status_code, 200)
        self.assertContains(sa_dash, 'Contact Information')
        self.assertContains(sa_dash, '9000111222')
        self.assertContains(sa_dash, 'paidfirst@inst.edu')

        sa_detail = sa_client.get(reverse('superadmin_admin_detail', args=[paid_first_admin.admin_id]))
        self.assertEqual(sa_detail.status_code, 200)
        self.assertContains(sa_detail, 'Admin Contact')
        self.assertContains(sa_detail, '9000111222')

        # Valid edit succeeds
        edit_ok = sa_client.post(reverse('superadmin_edit_admin', args=[paid_first_admin.admin_id]), {
            'admin_fullname': 'Paid First Updated',
            'institute_name': 'Updated Prime Academy',
            'admin_username': 'paid_first_updated',
            'admin_email': 'updated_prime@inst.edu',
            'admin_mobile': '9888111222',
            'location': 'Hyderabad Hi-Tech City',
            'next': 'superadmin_admin_detail',
        })
        self.assertRedirects(edit_ok, reverse('superadmin_admin_detail', args=[paid_first_admin.admin_id]))
        paid_first_admin.refresh_from_db()
        self.assertEqual(paid_first_admin.admin_fullname, 'Paid First Updated')
        self.assertEqual(paid_first_admin.institute_name, 'Updated Prime Academy')
        self.assertEqual(paid_first_admin.admin_username, 'paid_first_updated')
        self.assertEqual(paid_first_admin.admin_email, 'updated_prime@inst.edu')
        self.assertEqual(paid_first_admin.admin_mobile, '9888111222')
        self.assertEqual(paid_first_admin.location, 'Hyderabad Hi-Tech City')

        # Editing with another Admin's mobile or a Trainer's email is rejected cleanly
        edit_dup_mob = sa_client.post(reverse('superadmin_edit_admin', args=[paid_first_admin.admin_id]), {
            'admin_fullname': 'Paid First Updated',
            'institute_name': 'Updated Prime Academy',
            'admin_username': 'paid_first_updated',
            'admin_email': 'updated_prime@inst.edu',
            'admin_mobile': '9111222333',
            'location': 'Hyderabad',
        }, follow=True)
        self.assertContains(edit_dup_mob, 'Duplicate mobile numbers are not allowed')

        edit_dup_email = sa_client.post(reverse('superadmin_edit_admin', args=[paid_first_admin.admin_id]), {
            'admin_fullname': 'Paid First Updated',
            'institute_name': 'Updated Prime Academy',
            'admin_username': 'paid_first_updated',
            'admin_email': 'tr@trialspark.edu',
            'admin_mobile': '9888111222',
            'location': 'Hyderabad',
        }, follow=True)
        self.assertContains(edit_dup_email, 'already registered as a Trainer')

        # 8. Manual deactivation sets subscription_status = 'deactivated' ('Deactivated')
        sa_client.post(reverse('superadmin_update_subscription', args=[trial_admin.admin_id]), {
            'action': 'toggle_active',
        })
        trial_admin.refresh_from_db()
        self.assertFalse(trial_admin.is_active)
        self.assertEqual(trial_admin.subscription_status, 'deactivated')
        self.assertEqual(trial_admin.effective_subscription_status_display, 'Deactivated')

    def test_single_active_session_enforcement_for_admin_trainer_and_student(self):
        today = timezone.localdate()
        admin = AdminProfile.objects.create(
            admin_fullname='Madhu Owner',
            institute_name='Madhu Academy',
            admin_username='single_admin',
            admin_email='single_admin@madhu.edu',
            admin_password=hash_password('Admin@123'),
            subscription_plan='monthly',
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=30),
            is_active=True,
        )
        trainer = TrainerProfile.objects.create(
            trainer_full_name='Single Trainer',
            trainer_username='single_trainer',
            trainer_email='single_tr@madhu.edu',
            trainer_mobile='9444555666',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=admin,
        )
        student = StudentProfile.objects.create(
            student_fullname='Single Student',
            student_username='single_student',
            student_email='single_st@madhu.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin,
        )

        # 1. Admin: Login on System A, then login on System B -> System A is logged out, System B stays active
        a_sys1, a_sys2 = Client(), Client()
        self.assertRedirects(
            a_sys1.post(reverse('admin_panel_login'), {'username': 'single_admin', 'password': 'Admin@123'}),
            reverse('admin_panel_dashboard'),
        )
        a_dash1 = a_sys1.get(reverse('admin_panel_dashboard'))
        self.assertEqual(a_dash1.status_code, 200)
        self.assertContains(a_dash1, 'sidebar-brand-name')

        self.assertRedirects(
            a_sys2.post(reverse('admin_panel_login'), {'username': 'single_admin', 'password': 'Admin@123'}),
            reverse('admin_panel_dashboard'),
        )
        self.assertEqual(a_sys2.get(reverse('admin_panel_dashboard')).status_code, 200)

        # System A is now invalidated and redirected to login with clear notice
        a_sys1_kicked = a_sys1.get(reverse('admin_panel_dashboard'), follow=True)
        self.assertRedirects(a_sys1_kicked, reverse('admin_panel_login'))
        self.assertContains(a_sys1_kicked, 'another device or browser')

        # Old System A hitting logout must NOT log out the active System B
        a_sys1.get(reverse('admin_panel_logout'))
        self.assertEqual(a_sys2.get(reverse('admin_panel_dashboard')).status_code, 200)

        # 2. Trainer: Login on System A, then login on System B -> System A is logged out, System B stays active
        t_sys1, t_sys2 = Client(), Client()
        self.assertRedirects(
            t_sys1.post(reverse('trainer_login'), {'username': 'single_trainer', 'password': 'Train@123'}),
            reverse('trainer_dashboard'),
        )
        self.assertEqual(t_sys1.get(reverse('trainer_dashboard')).status_code, 200)

        self.assertRedirects(
            t_sys2.post(reverse('trainer_login'), {'username': 'single_trainer', 'password': 'Train@123'}),
            reverse('trainer_dashboard'),
        )
        self.assertEqual(t_sys2.get(reverse('trainer_dashboard')).status_code, 200)

        t_sys1_kicked = t_sys1.get(reverse('trainer_dashboard'), follow=True)
        self.assertRedirects(t_sys1_kicked, reverse('trainer_login'))
        self.assertContains(t_sys1_kicked, 'another device or browser')
        self.assertEqual(t_sys2.get(reverse('trainer_dashboard')).status_code, 200)

        # 3. Student: Login on System A, then login on System B -> System A is logged out, System B stays active
        s_sys1, s_sys2 = Client(), Client()
        self.assertRedirects(
            s_sys1.post(reverse('student_login'), {'username': 'single_student', 'password': 'Stud@123'}),
            reverse('student_dashboard'),
        )
        self.assertEqual(s_sys1.get(reverse('student_dashboard')).status_code, 200)

        self.assertRedirects(
            s_sys2.post(reverse('student_login'), {'username': 'single_student', 'password': 'Stud@123'}),
            reverse('student_dashboard'),
        )
        self.assertEqual(s_sys2.get(reverse('student_dashboard')).status_code, 200)

        s_sys1_kicked = s_sys1.get(reverse('student_dashboard'), follow=True)
        self.assertRedirects(s_sys1_kicked, reverse('student_login'))
        self.assertContains(s_sys1_kicked, 'another device or browser')
        self.assertEqual(s_sys2.get(reverse('student_dashboard')).status_code, 200)

    def test_dynamic_question_bank_50_mcqs_and_batch_locked_random_15_selection(self):
        from admin_meet.exam_utils import ensure_default_exam_catalog
        from admin_meet.models import (
            ActivatedTopic,
            ActivatedTopicQuestion,
            BatchSubCourse,
            MCQQuestion,
            SubCourse,
            Topic,
        )

        ensure_default_exam_catalog()

        # 1. Verify all 21 built-in topics have 50 dynamic Question Bank MCQs linked to SubCourse & Topic
        built_in_topics = list(Topic.objects.filter(subcourse__created_by_admin__isnull=True).select_related('subcourse'))
        self.assertEqual(len(built_in_topics), 21)
        for t in built_in_topics:
            qs = MCQQuestion.objects.filter(topic=t, subcourse=t.subcourse, is_active=True)
            self.assertEqual(qs.count(), 50, f'Expected 50 MCQs for {t.title}')

        # Setup Institute Admin, Trainer, 2 Students in Batch A, 1 Student in Batch B
        today = timezone.localdate()
        admin = AdminProfile.objects.create(
            admin_fullname='QB Admin',
            admin_username='qb_admin',
            admin_email='qb_admin@inst.edu',
            admin_mobile='9777888999',
            admin_password=hash_password('Admin@123'),
            subscription_plan='yearly',
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=365),
            is_active=True,
        )
        trainer = TrainerProfile.objects.create(
            trainer_full_name='QB Trainer',
            trainer_username='qb_trainer',
            trainer_email='qb_tr@inst.edu',
            trainer_mobile='9777888111',
            trainer_password=hash_password('Train@123'),
            trainer_status='active',
            created_by_admin=admin,
        )
        st1 = StudentProfile.objects.create(
            student_fullname='BatchA Student One',
            student_username='qb_st1',
            student_email='qb_st1@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin,
        )
        st2 = StudentProfile.objects.create(
            student_fullname='BatchA Student Two',
            student_username='qb_st2',
            student_email='qb_st2@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin,
        )
        st3 = StudentProfile.objects.create(
            student_fullname='BatchB Student Three',
            student_username='qb_st3',
            student_email='qb_st3@inst.edu',
            student_password=hash_password('Stud@123'),
            created_by_admin=admin,
        )

        course = CourseCurriculum.objects.create(
            course_title='Dynamic Exam Course',
            course_status='published',
            created_by_admin=admin,
        )
        html_sc = SubCourse.objects.get(name='HTML', created_by_admin__isnull=True)
        html_topic = Topic.objects.filter(subcourse=html_sc).order_by('order').first()

        # 2. Admin Question Bank CRUD: open page, create 51st question, edit it, and delete it
        a_client = Client()
        a_client.post(reverse('admin_panel_login'), {'username': 'qb_admin', 'password': 'Admin@123'})
        qb_page = a_client.get(reverse('admin_panel_question_bank'), {
            'subcourse_id': str(html_sc.subcourse_id),
            'topic_id': str(html_topic.topic_id),
        })
        self.assertEqual(qb_page.status_code, 200)
        self.assertEqual(qb_page.context['total_topic_questions'], 50)

        a_client.post(reverse('admin_panel_question_bank'), {
            'action': 'create',
            'subcourse_id': str(html_sc.subcourse_id),
            'topic_id': str(html_topic.topic_id),
            'question_text': 'Dynamic Custom HTML Question 51?',
            'option_a': 'Alpha',
            'option_b': 'Beta',
            'option_c': 'Gamma',
            'option_d': 'Delta',
            'correct_option': 'C',
        })
        custom_q = MCQQuestion.objects.get(question_text='Dynamic Custom HTML Question 51?')
        self.assertEqual(custom_q.subcourse_id, html_sc.subcourse_id)
        self.assertEqual(MCQQuestion.objects.filter(topic=html_topic, is_active=True).count(), 51)

        a_client.post(reverse('admin_panel_question_bank'), {
            'action': 'edit',
            'question_id': str(custom_q.question_id),
            'question_text': 'Dynamic Custom HTML Question 51 Edited?',
            'option_a': 'Alpha',
            'option_b': 'Beta',
            'option_c': 'Gamma',
            'option_d': 'Delta',
            'correct_option': 'B',
        })
        custom_q.refresh_from_db()
        self.assertEqual(custom_q.question_text, 'Dynamic Custom HTML Question 51 Edited?')
        self.assertEqual(custom_q.correct_option, 'B')

        a_client.post(reverse('admin_panel_question_bank'), {
            'action': 'delete',
            'question_id': str(custom_q.question_id),
        })
        self.assertEqual(MCQQuestion.objects.filter(topic=html_topic, is_active=True).count(), 50)

        # 3. Create Batch A & Batch B mapped to HTML
        batch_a = Batch.objects.create(course=course, trainer=trainer, batch_title='QB Batch A', batch_status='on_going', created_by_admin=admin)
        batch_b = Batch.objects.create(course=course, trainer=trainer, batch_title='QB Batch B', batch_status='on_going', created_by_admin=admin)
        bs_a = BatchSubCourse.objects.create(batch=batch_a, subcourse=html_sc)
        bs_b = BatchSubCourse.objects.create(batch=batch_b, subcourse=html_sc)
        BatchEnrollment.objects.create(batch=batch_a, student=st1, status='active')
        BatchEnrollment.objects.create(batch=batch_a, student=st2, status='active')
        BatchEnrollment.objects.create(batch=batch_b, student=st3, status='active')

        # 4. Trainer activates HTML Topic 1 for Batch A and for Batch B
        t_client = Client()
        t_client.post(reverse('trainer_login'), {'username': 'qb_trainer', 'password': 'Train@123'})
        t_client.post(reverse('trainer_activate_topics'), {
            'batch_id': str(batch_a.batch_id),
            'batch_subcourse_id': str(bs_a.batch_subcourse_id),
            'topic_ids': [str(html_topic.topic_id)],
        })
        t_client.post(reverse('trainer_activate_topics'), {
            'batch_id': str(batch_b.batch_id),
            'batch_subcourse_id': str(bs_b.batch_subcourse_id),
            'topic_ids': [str(html_topic.topic_id)],
        })

        act_a = ActivatedTopic.objects.get(batch=batch_a, topic=html_topic)
        act_b = ActivatedTopic.objects.get(batch=batch_b, topic=html_topic)

        # Both batches have exactly 15 locked questions drawn from the 50-MCQ DB pool
        self.assertEqual(ActivatedTopicQuestion.objects.filter(activated_topic=act_a).count(), 15)
        self.assertEqual(ActivatedTopicQuestion.objects.filter(activated_topic=act_b).count(), 15)

        # 5. Student 1 & Student 2 in Batch A get the EXACT SAME 15 questions in the EXACT SAME sequence!
        s1_client = Client()
        s1_client.post(reverse('student_login'), {'username': 'qb_st1', 'password': 'Stud@123'})
        s1_exam = s1_client.get(reverse('student_take_exam', args=[act_a.activation_id]))
        s1_qids = [q.question_id for q in s1_exam.context['questions']]

        s2_client = Client()
        s2_client.post(reverse('student_login'), {'username': 'qb_st2', 'password': 'Stud@123'})
        s2_exam = s2_client.get(reverse('student_take_exam', args=[act_a.activation_id]))
        s2_qids = [q.question_id for q in s2_exam.context['questions']]

        self.assertEqual(len(s1_qids), 15)
        self.assertEqual(len(set(s1_qids)), 15)  # All 15 distinct
        self.assertEqual(s1_qids, s2_qids)       # Exact same 15 questions & sequence across the whole batch!

        # 6. Student 3 in Batch B gets Batch B's own independently drawn random 15 questions
        s3_client = Client()
        s3_client.post(reverse('student_login'), {'username': 'qb_st3', 'password': 'Stud@123'})
        s3_exam = s3_client.get(reverse('student_take_exam', args=[act_b.activation_id]))
        s3_qids = [q.question_id for q in s3_exam.context['questions']]
        self.assertEqual(len(s3_qids), 15)
        self.assertEqual(len(set(s3_qids)), 15)
        # Probability of two independent random.sample(50, 15) having identical ordered lists is ~10^-25
        self.assertNotEqual(s1_qids, s3_qids)

    def test_superadmin_dashboard_shows_admin_username_and_encrypted_password(self):
        from admin_meet.session_auth import verify_password

        SuperAdminProfile.objects.create(
            full_name='Root Super Admin',
            username='root_super',
            email='root@super.edu',
            password=hash_password('SuperPassword123'),
            is_active=True,
        )

        sa_client = Client()
        sa_client.post(reverse('superadmin_login'), {
            'username': 'root_super',
            'password': 'SuperPassword123',
        })

        # 1. Create an Institute Admin via Super Admin -> stores PBKDF2 hash + Fernet encrypted password
        resp = sa_client.post(reverse('superadmin_create_admin'), {
            'admin_fullname': 'Nova Institute',
            'admin_username': 'nova_admin',
            'admin_email': 'nova@inst.edu',
            'admin_mobile': '9123456780',
            'location': 'Bengaluru',
            'admin_password': 'NovaPass@2026',
            'subscription_plan': 'monthly',
            'next': 'superadmin_dashboard',
        })
        self.assertEqual(resp.status_code, 302)

        admin_obj = AdminProfile.objects.get(admin_username='nova_admin')
        self.assertNotEqual(admin_obj.admin_password, 'NovaPass@2026')
        self.assertTrue(verify_password('NovaPass@2026', admin_obj.admin_password))
        self.assertTrue(admin_obj.encrypted_password)
        self.assertNotEqual(admin_obj.encrypted_password, 'NovaPass@2026')
        self.assertEqual(admin_obj.decrypted_password, 'NovaPass@2026')

        # 2. Super Admin dashboard Admin-Wise table displays username & decrypted password (toggleable)
        dash = sa_client.get(reverse('superadmin_dashboard'))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, 'Login Credentials')
        self.assertContains(dash, 'nova_admin')
        self.assertContains(dash, 'data-plain="NovaPass@2026"')

        # 3. Editing profile without password keeps password intact
        sa_client.post(reverse('superadmin_edit_admin', args=[admin_obj.admin_id]), {
            'admin_fullname': 'Nova Institute Updated',
            'institute_name': 'Nova Tech Academy',
            'admin_username': 'nova_admin',
            'admin_email': 'nova@inst.edu',
            'admin_mobile': '9123456780',
            'location': 'Bengaluru',
            'admin_password': '',
            'next': 'superadmin_dashboard',
        })
        admin_obj.refresh_from_db()
        self.assertEqual(admin_obj.decrypted_password, 'NovaPass@2026')
        self.assertTrue(verify_password('NovaPass@2026', admin_obj.admin_password))

        # 4. Updating password via Edit Admin modal updates both auth hash & Super Admin display
        sa_client.post(reverse('superadmin_edit_admin', args=[admin_obj.admin_id]), {
            'admin_fullname': 'Nova Institute Updated',
            'institute_name': 'Nova Tech Academy',
            'admin_username': 'nova_admin',
            'admin_email': 'nova@inst.edu',
            'admin_mobile': '9123456780',
            'location': 'Bengaluru',
            'admin_password': 'UpdatedPass#99',
            'next': 'superadmin_dashboard',
        })
        admin_obj.refresh_from_db()
        self.assertEqual(admin_obj.decrypted_password, 'UpdatedPass#99')
        self.assertTrue(verify_password('UpdatedPass#99', admin_obj.admin_password))
        dash2 = sa_client.get(reverse('superadmin_dashboard'))
        self.assertContains(dash2, 'data-plain="UpdatedPass#99"')

        # 5. Resetting password via Admin Detail page also updates Super Admin table & detail view
        sa_client.post(reverse('superadmin_update_subscription', args=[admin_obj.admin_id]), {
            'action': 'reset_password',
            'new_password': 'ResetPass@777',
        })
        admin_obj.refresh_from_db()
        self.assertEqual(admin_obj.decrypted_password, 'ResetPass@777')
        self.assertTrue(verify_password('ResetPass@777', admin_obj.admin_password))
        detail = sa_client.get(reverse('superadmin_admin_detail', args=[admin_obj.admin_id]))
        self.assertContains(detail, 'data-plain="ResetPass@777"')


class ClassroomWebSocketTests(TransactionTestCase):
    def setUp(self):
        ROOMS.clear()
        self.trainer = TrainerProfile.objects.create(
            trainer_full_name='Chandra Trainer',
            trainer_username='ws_trainer',
            trainer_password=hash_password('secret123'),
            trainer_mobile='9999990002',
            trainer_email='ws_trainer@example.com',
            trainer_status='active',
        )
        self.student1 = StudentProfile.objects.create(
            student_fullname='Rahul One',
            student_username='ws_rahul',
            student_email='ws_rahul@example.com',
            student_password=hash_password('pass123'),
        )
        self.student2 = StudentProfile.objects.create(
            student_fullname='Priya Two',
            student_username='ws_priya',
            student_email='ws_priya@example.com',
            student_password=hash_password('pass123'),
        )
        self.outsider = StudentProfile.objects.create(
            student_fullname='Outsider',
            student_username='ws_out',
            student_email='ws_out@example.com',
            student_password=hash_password('pass123'),
        )
        self.course = CourseCurriculum.objects.create(course_title='WebRTC Course', course_status='published')
        self.batch = Batch.objects.create(
            course=self.course,
            trainer=self.trainer,
            batch_title='WS Batch',
            batch_status='on_going',
        )
        BatchEnrollment.objects.create(batch=self.batch, student=self.student1, status='active')
        BatchEnrollment.objects.create(batch=self.batch, student=self.student2, status='active')

        now = timezone.localtime()
        self.live_class = LiveClass.objects.create(
            batch=self.batch,
            session_title='Live WebRTC Session',
            meeting_id=uuid.uuid4().hex[:12],
            scheduled_date=now.date(),
            starting_time=now.time().replace(microsecond=0),
            ending_time=(now + timedelta(hours=1)).time().replace(microsecond=0),
            actual_start_time=timezone.now(),
            created_by=self.trainer,
            status='active',
        )

    def _session_cookie_headers(self, url_name, username, password):
        client = Client()
        client.post(reverse(url_name), {'username': username, 'password': password})
        session_key = client.cookies['sessionid'].value
        return [(b'cookie', f'sessionid={session_key}'.encode('utf-8'))]

    def test_waiting_room_one_by_one_admit_webrtc_screen_share_chat_and_end_class(self):
        app = SessionMiddlewareStack(URLRouter(admin_meet.routing.websocket_urlpatterns))

        trainer_headers = self._session_cookie_headers('trainer_login', 'ws_trainer', 'secret123')
        s1_headers = self._session_cookie_headers('student_login', 'ws_rahul', 'pass123')
        s2_headers = self._session_cookie_headers('student_login', 'ws_priya', 'pass123')
        out_headers = self._session_cookie_headers('student_login', 'ws_out', 'pass123')

        meeting_id = self.live_class.meeting_id

        async def scenario():
            trainer_ws = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=trainer', headers=trainer_headers)
            connected, _ = await trainer_ws.connect()
            self.assertTrue(connected)
            init_state = await trainer_ws.receive_json_from()
            self.assertEqual(init_state['type'], 'room_state')
            trainer_ch = init_state['your_channel']

            # Unenrolled student is rejected
            out_ws = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=student', headers=out_headers)
            await out_ws.connect()
            err_msg = await out_ws.receive_json_from()
            self.assertEqual(err_msg['type'], 'connection_error')
            await out_ws.disconnect()

            # Student 1 and Student 2 enter Waiting Room
            s1_ws = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=student', headers=s1_headers)
            self.assertTrue((await s1_ws.connect())[0])
            s1_wait = await s1_ws.receive_json_from()
            self.assertEqual(s1_wait['type'], 'waiting_for_approval')
            s1_ch = s1_wait['your_channel']

            t_notif1 = await trainer_ws.receive_json_from()
            self.assertEqual(t_notif1['type'], 'student_waiting')
            self.assertEqual(len(t_notif1['waiting_list']), 1)

            s2_ws = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=student', headers=s2_headers)
            self.assertTrue((await s2_ws.connect())[0])
            s2_wait = await s2_ws.receive_json_from()
            self.assertEqual(s2_wait['type'], 'waiting_for_approval')
            s2_ch = s2_wait['your_channel']

            t_notif2 = await trainer_ws.receive_json_from()
            self.assertEqual(t_notif2['type'], 'student_waiting')
            self.assertEqual(len(t_notif2['waiting_list']), 2)

            # Trainer admits Student 1 first (Student 2 stays waiting)
            await trainer_ws.send_json_to({'action': 'admit_student', 'target_channel': s1_ch})
            s1_admitted = await s1_ws.receive_json_from()
            self.assertEqual(s1_admitted['type'], 'admitted')

            t_after_admit1 = await trainer_ws.receive_json_from()
            self.assertEqual(t_after_admit1['type'], 'waiting_list_updated')
            self.assertEqual(len(t_after_admit1['waiting_list']), 1)
            self.assertEqual(t_after_admit1['waiting_list'][0]['channel_name'], s2_ch)

            # Student 1 signals peer_ready -> Trainer receives peer_joined
            await s1_ws.send_json_to({'action': 'peer_ready'})
            t_peer_joined = await trainer_ws.receive_json_from()
            self.assertEqual(t_peer_joined['type'], 'peer_joined')
            self.assertEqual(t_peer_joined['peer']['channel_name'], s1_ch)

            # Trainer relays WebRTC offer to Student 1
            await trainer_ws.send_json_to({
                'action': 'signal',
                'target_channel': s1_ch,
                'data': {'sdp': {'type': 'offer', 'sdp': 'v=0-fake-offer'}},
            })
            s1_sig = await s1_ws.receive_json_from()
            self.assertEqual(s1_sig['type'], 'signal')
            self.assertEqual(s1_sig['sender_channel'], trainer_ch)
            self.assertEqual(s1_sig['data']['sdp']['type'], 'offer')

            # Trainer starts screen share -> Student 1 receives screen_share_state
            await trainer_ws.send_json_to({'action': 'screen_share_state', 'active': True})
            t_ss = await trainer_ws.receive_json_from()
            s1_ss = await s1_ws.receive_json_from()
            self.assertEqual(t_ss['type'], 'screen_share_state')
            self.assertTrue(s1_ss['active'])
            self.assertEqual(s1_ss['channel_name'], trainer_ch)

            # Student 1 unmutes themselves to communicate -> Trainer sees media_state_updated
            await s1_ws.send_json_to({'action': 'media_state', 'is_muted': False})
            t_media = await trainer_ws.receive_json_from()
            s1_media = await s1_ws.receive_json_from()
            self.assertEqual(t_media['type'], 'media_state_updated')
            self.assertFalse(t_media['is_muted'])
            self.assertFalse(s1_media['is_muted'])

            # Live chat between Student 1 and Trainer
            await s1_ws.send_json_to({'action': 'chat', 'message': 'Sir, screen is clearly visible!'})
            t_chat = await trainer_ws.receive_json_from()
            s1_chat = await s1_ws.receive_json_from()
            self.assertEqual(t_chat['type'], 'chat_message')
            self.assertEqual(t_chat['message'], 'Sir, screen is clearly visible!')
            self.assertEqual(s1_chat['message'], 'Sir, screen is clearly visible!')

            # Trainer now admits Student 2 (one after another)
            await trainer_ws.send_json_to({'action': 'admit_student', 'target_channel': s2_ch})
            s2_admitted = await s2_ws.receive_json_from()
            self.assertEqual(s2_admitted['type'], 'admitted')
            # Late-admitted student immediately sees active screen sharer & chat history
            self.assertEqual(s2_admitted['screen_sharer']['channel_name'], trainer_ch)
            self.assertEqual(len(s2_admitted['chat_history']), 1)

            t_after_admit2 = await trainer_ws.receive_json_from()
            self.assertEqual(len(t_after_admit2['waiting_list']), 0)

            # Trainer ends the class -> everyone receives class_ended
            await trainer_ws.send_json_to({'action': 'end_class'})
            t_end = await trainer_ws.receive_json_from()
            s1_end = await s1_ws.receive_json_from()
            s2_end = await s2_ws.receive_json_from()
            self.assertEqual(t_end['type'], 'class_ended')
            self.assertEqual(s1_end['type'], 'class_ended')
            self.assertEqual(s2_end['type'], 'class_ended')

            await trainer_ws.disconnect()
            await s1_ws.disconnect()
            await s2_ws.disconnect()

        async_to_sync(scenario)()

        # Verify DB state updated cleanly
        self.live_class.refresh_from_db()
        self.assertEqual(self.live_class.status, 'completed')
        self.assertIsNotNone(self.live_class.actual_end_time)
        self.assertEqual(Attendance.objects.filter(live_class=self.live_class).count(), 2)

    def test_cancel_before_approval_session_approval_persistence_direct_rejoin_and_no_duplicates(self):
        from admin_meet.consumers import ROOMS
        app = SessionMiddlewareStack(URLRouter(admin_meet.routing.websocket_urlpatterns))

        trainer_headers = self._session_cookie_headers('trainer_login', 'ws_trainer', 'secret123')
        s1_headers = self._session_cookie_headers('student_login', 'ws_rahul', 'pass123')
        meeting_id = self.live_class.meeting_id
        s1_uid = str(self.student1.student_id)

        # Create a second live session to verify approval is scoped per session
        now = timezone.localtime()
        second_session = LiveClass.objects.create(
            batch=self.batch,
            session_title='Second Live Session',
            meeting_id=uuid.uuid4().hex[:12],
            scheduled_date=now.date(),
            starting_time=now.time().replace(microsecond=0),
            ending_time=(now + timedelta(hours=1)).time().replace(microsecond=0),
            actual_start_time=timezone.now(),
            created_by=self.trainer,
            status='active',
        )

        async def scenario():
            # 1. Trainer joins session
            trainer_ws = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=trainer', headers=trainer_headers)
            self.assertTrue((await trainer_ws.connect())[0])
            init_state = await trainer_ws.receive_json_from()
            self.assertEqual(init_state['type'], 'room_state')

            # 2. Student clicks Join, then clicks Back (cancel_join) BEFORE trainer approves
            s1_ws_cancel = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=student', headers=s1_headers)
            self.assertTrue((await s1_ws_cancel.connect())[0])
            wait_msg = await s1_ws_cancel.receive_json_from()
            self.assertEqual(wait_msg['type'], 'waiting_for_approval')
            stale_ch = wait_msg['your_channel']

            t_wait = await trainer_ws.receive_json_from()
            self.assertEqual(t_wait['type'], 'student_waiting')
            self.assertEqual(len(t_wait['waiting_list']), 1)

            # Student clicks Back -> sends cancel_join and disconnects
            await s1_ws_cancel.send_json_to({'action': 'cancel_join'})
            t_cancel = await trainer_ws.receive_json_from()
            self.assertEqual(t_cancel['type'], 'student_waiting')
            self.assertIsNone(t_cancel['student'])
            self.assertEqual(t_cancel['cancelled_user_id'], s1_uid)
            self.assertEqual(len(t_cancel['waiting_list']), 0)
            await s1_ws_cancel.disconnect()

            # Trainer clicking Allow on already-cancelled channel does NOT approve student
            await trainer_ws.send_json_to({'action': 'admit_student', 'target_channel': stale_ch})
            t_sync = await trainer_ws.receive_json_from()
            self.assertEqual(t_sync['type'], 'waiting_list_updated')
            self.assertEqual(len(t_sync['waiting_list']), 0)
            self.assertNotIn(s1_uid, ROOMS[meeting_id]['approved_user_ids'])

            # 3. Student joins again -> trainer approves ONCE
            s1_ws = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=student', headers=s1_headers)
            self.assertTrue((await s1_ws.connect())[0])
            wait_msg2 = await s1_ws.receive_json_from()
            self.assertEqual(wait_msg2['type'], 'waiting_for_approval')
            s1_ch = wait_msg2['your_channel']

            t_wait2 = await trainer_ws.receive_json_from()
            self.assertEqual(t_wait2['type'], 'student_waiting')
            self.assertEqual(len(t_wait2['waiting_list']), 1)

            await trainer_ws.send_json_to({'action': 'admit_student', 'target_channel': s1_ch})
            s1_adm = await s1_ws.receive_json_from()
            self.assertEqual(s1_adm['type'], 'admitted')
            self.assertFalse(s1_adm['rejoined'])

            t_after_adm = await trainer_ws.receive_json_from()
            self.assertEqual(t_after_adm['type'], 'waiting_list_updated')
            self.assertEqual(len(t_after_adm['waiting_list']), 0)
            self.assertEqual(len(t_after_adm['participants']), 2)
            self.assertIn(s1_uid, ROOMS[meeting_id]['approved_user_ids'])

            # 4. Already-approved student clicks Back (leave_room) -> removed from active meeting, approval preserved
            await s1_ws.send_json_to({'action': 'leave_room'})
            t_left = await trainer_ws.receive_json_from()
            self.assertEqual(t_left['type'], 'peer_left')
            self.assertEqual(t_left['user_id'], s1_uid)
            self.assertEqual(len(t_left['participants']), 1)
            self.assertIn(s1_uid, ROOMS[meeting_id]['approved_user_ids'])
            await s1_ws.disconnect()

            # Rejoin SAME session -> enters directly without trainer approval request!
            s1_ws_rejoin = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=student', headers=s1_headers)
            self.assertTrue((await s1_ws_rejoin.connect())[0])
            s1_re = await s1_ws_rejoin.receive_json_from()
            self.assertEqual(s1_re['type'], 'admitted')
            self.assertTrue(s1_re['rejoined'])
            # Student receives participants_updated too
            s1_pu = await s1_ws_rejoin.receive_json_from()
            self.assertEqual(s1_pu['type'], 'participants_updated')

            # Trainer gets participants_updated (NOT student_waiting!)
            t_re = await trainer_ws.receive_json_from()
            self.assertEqual(t_re['type'], 'participants_updated')
            self.assertEqual(len(t_re['participants']), 2)

            # 5. Same student opens a second connection -> old channel evicted, NO duplicate participant profile!
            s1_ws_dup = WebsocketCommunicator(app, f'/ws/meeting/{meeting_id}/?role=student', headers=s1_headers)
            self.assertTrue((await s1_ws_dup.connect())[0])
            s1_dup_adm = await s1_ws_dup.receive_json_from()
            self.assertEqual(s1_dup_adm['type'], 'admitted')
            student_entries = [p for p in s1_dup_adm['participants'] if p['user_id'] == s1_uid]
            self.assertEqual(len(student_entries), 1)
            self.assertEqual(len(s1_dup_adm['participants']), 2)

            await s1_ws_rejoin.disconnect()
            await s1_ws_dup.disconnect()
            await trainer_ws.disconnect()

            # 6. Joining a DIFFERENT session still requires fresh approval
            s1_ws_sess2 = WebsocketCommunicator(
                app, f'/ws/meeting/{second_session.meeting_id}/?role=student', headers=s1_headers
            )
            self.assertTrue((await s1_ws_sess2.connect())[0])
            sess2_msg = await s1_ws_sess2.receive_json_from()
            self.assertEqual(sess2_msg['type'], 'waiting_for_approval')
            await s1_ws_sess2.disconnect()

        async_to_sync(scenario)()
