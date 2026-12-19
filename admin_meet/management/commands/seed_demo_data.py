import uuid
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from admin_meet.models import (
    AdminProfile,
    Assignment,
    Batch,
    BatchEnrollment,
    CourseCurriculum,
    LiveClass,
    SuperAdminProfile,
)
from admin_meet.session_auth import hash_password
from student.models import StudentProfile
from trainer.models import TrainerProfile


class Command(BaseCommand):
    help = 'Seed sample superadmin, admin, trainer, students, course, batch, scheduled session, and assignment.'

    def handle(self, *args, **options):
        sa, sa_created = SuperAdminProfile.objects.get_or_create(
            username='superadmin',
            defaults={
                'full_name': 'Platform Super Admin',
                'email': 'superadmin@tifactmeet.edu',
                'password': hash_password('superadmin123'),
                'is_active': True,
            },
        )
        self.stdout.write(self.style.SUCCESS(
            f'Super Admin: {sa.username} / superadmin123 ({"created" if sa_created else "existing"})'
        ))

        today = timezone.localdate()
        admin_prof, a_created = AdminProfile.objects.get_or_create(
            admin_username='admin1',
            defaults={
                'admin_fullname': 'Institute Admin',
                'admin_email': 'admin1@academy.edu',
                'admin_mobile': '9876543200',
                'location': 'Hyderabad',
                'admin_password': hash_password('admin123'),
                'subscription_plan': 'yearly',
                'subscription_price': 11999,
                'subscription_start_date': today,
                'subscription_end_date': today + timedelta(days=365),
                'is_active': True,
            },
        )
        self.stdout.write(self.style.SUCCESS(
            f'Institute Admin: {admin_prof.admin_username} / admin123 ({"created" if a_created else "existing"})'
        ))

        trainer, created = TrainerProfile.objects.get_or_create(
            trainer_username='trainer1',
            defaults={
                'trainer_full_name': 'Chandra Sekhar',
                'trainer_password': hash_password('trainer123'),
                'trainer_mobile': '9876543210',
                'trainer_email': 'trainer1@academy.edu',
                'trainer_skills': ['Python', 'Django', 'WebRTC'],
                'trainer_experience': 6,
                'trainer_qualification': 'M.Tech Computer Science',
                'trainer_status': 'active',
                'created_by_admin': admin_prof,
            },
        )
        if trainer.created_by_admin is None:
            trainer.created_by_admin = admin_prof
            trainer.save(update_fields=['created_by_admin'])
        self.stdout.write(self.style.SUCCESS(
            f'Trainer: {trainer.trainer_username} / trainer123 ({"created" if created else "existing"})'
        ))

        course, _ = CourseCurriculum.objects.get_or_create(
            course_title='Python Full Stack Development',
            defaults={
                'course_description': 'Complete Python, Django, REST APIs, and Frontend Bootcamp',
                'course_duration': '12 Weeks',
                'course_status': 'published',
                'created_by_admin': admin_prof,
            },
        )
        if course.created_by_admin is None:
            course.created_by_admin = admin_prof
            course.save(update_fields=['created_by_admin'])

        now = timezone.localtime()
        batch_start = (now - timedelta(minutes=10)).time().replace(second=0, microsecond=0)
        batch_end = (now + timedelta(hours=1)).time().replace(second=0, microsecond=0)

        batch, _ = Batch.objects.get_or_create(
            batch_title='Python Full Stack - Batch A',
            trainer=trainer,
            defaults={
                'course': course,
                'batch_descriptions': 'Interactive live batch covering Python & Django',
                'start_time': batch_start,
                'end_time': batch_end,
                'batch_days': 'daily',
                'total_batch_duration_in_sessions': 40,
                'room_name': 'python-batch-a',
                'batch_status': 'on_going',
                'created_by_admin': admin_prof,
            },
        )
        if batch.created_by_admin is None:
            batch.created_by_admin = admin_prof
            batch.save(update_fields=['created_by_admin'])

        students_spec = [
            ('rahul_s', 'Rahul Sharma', 'rahul@academy.edu', 'student123'),
            ('priya_k', 'Priya Kumar', 'priya@academy.edu', 'student123'),
            ('amit_v', 'Amit Verma', 'amit@academy.edu', 'student123'),
        ]
        for uname, fname, email, pwd in students_spec:
            st, st_created = StudentProfile.objects.get_or_create(
                student_username=uname,
                defaults={
                    'student_fullname': fname,
                    'student_email': email,
                    'student_password': hash_password(pwd),
                    'created_by_admin': admin_prof,
                },
            )
            if st.created_by_admin is None:
                st.created_by_admin = admin_prof
                st.save(update_fields=['created_by_admin'])
            BatchEnrollment.objects.get_or_create(
                batch=batch,
                student=st,
                defaults={'status': 'active'},
            )
            self.stdout.write(self.style.SUCCESS(
                f'Student: {uname} / {pwd} ({"created" if st_created else "existing"}) -> enrolled in {batch.batch_title}'
            ))

        batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
        batch.save(update_fields=['total_strength'])

        now = timezone.localtime()
        LiveClass.objects.get_or_create(
            batch=batch,
            session_title='Session 1: Django Architecture & Live Q&A',
            defaults={
                'session_description': 'Introduction to Django MTV pattern, sessions, and real-time classes.',
                'meeting_id': uuid.uuid4().hex[:12],
                'scheduled_date': now.date(),
                'starting_time': now.time().replace(microsecond=0),
                'ending_time': (now + timedelta(hours=1)).time().replace(microsecond=0),
                'created_by': trainer,
                'status': 'scheduled',
            },
        )

        Assignment.objects.get_or_create(
            batch=batch,
            assignment_title='Build a Student Registration Form',
            defaults={
                'question': 'Create a Django view and template to register students using session validation.',
                'total_marks': 100,
                'due_date': timezone.now() + timedelta(days=7),
                'allow_resubmission': True,
                'max_attempts': 3,
                'is_published': True,
                'created_by': trainer,
            },
        )

        self.stdout.write(self.style.SUCCESS('Demo data ready!'))
