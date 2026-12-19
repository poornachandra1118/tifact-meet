from datetime import date, time, timedelta
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from admin_meet.models import (
    ActivatedTopic,
    AdminProfile,
    Attendance,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    CourseCurriculum,
    LiveClass,
    SubCourse,
    Subject,
    Topic,
)
from admin_meet.session_auth import hash_password
from admin_meet.subscription_utils import deactivate_admin_cascade
from branch.models import (
    Branch,
    Employee,
    EmployeePerformanceReview,
    EmployeeTask,
    EmployeeWorkHistory,
    StudentBatchTransferLog,
    StudentBranchTransfer,
    StudentStatusLog,
)
from branch.services import build_dashboard_analytics, check_trainer_schedule_conflict
from student.models import StudentProfile
from trainer.models import TrainerProfile


class MultiBranchAndRBACTests(TestCase):
    def setUp(self):
        today = timezone.localdate()
        self.admin = AdminProfile.objects.create(
            admin_fullname='Main Institute Admin',
            institute_name='Apex Tech Academy',
            admin_username='apex_admin',
            admin_email='admin@apextech.edu',
            admin_mobile='9000011111',
            admin_password=hash_password('Admin@123'),
            subscription_plan='yearly',
            subscription_start_date=today,
            subscription_end_date=today + timedelta(days=365),
            subscription_status='active',
            is_active=True,
        )

        # Two branches under the same Admin
        self.branch_a = Branch.objects.create(
            created_by_admin=self.admin,
            branch_name='Hyderabad North',
            branch_code='HYD-N',
            city='Hyderabad',
            is_active=True,
        )
        self.branch_b = Branch.objects.create(
            created_by_admin=self.admin,
            branch_name='Bengaluru East',
            branch_code='BLR-E',
            city='Bengaluru',
            is_active=True,
        )

        # Branch Managers for Branch A and Branch B
        self.bm_a = Employee.objects.create(
            created_by_admin=self.admin,
            branch=self.branch_a,
            full_name='Anita Manager',
            username='bm_north',
            email='bm.north@apextech.edu',
            mobile='9111100001',
            password=hash_password('Manager@123'),
            designation='branch_manager',
            is_active=True,
        )
        self.branch_a.branch_manager = self.bm_a
        self.branch_a.save(update_fields=['branch_manager'])

        self.bm_b = Employee.objects.create(
            created_by_admin=self.admin,
            branch=self.branch_b,
            full_name='Bharat Manager',
            username='bm_east',
            email='bm.east@apextech.edu',
            mobile='9111100002',
            password=hash_password('Manager@123'),
            designation='branch_manager',
            is_active=True,
        )
        self.branch_b.branch_manager = self.bm_b
        self.branch_b.save(update_fields=['branch_manager'])

        # Trainers (one per branch)
        self.trainer_a = TrainerProfile.objects.create(
            trainer_full_name='Trainer Alpha',
            trainer_username='tr_alpha',
            trainer_email='alpha@apextech.edu',
            trainer_mobile='9222200001',
            trainer_password=hash_password('Trainer@123'),
            created_by_admin=self.admin,
            branch=self.branch_a,
            trainer_status='active',
            is_active=True,
        )
        self.trainer_b = TrainerProfile.objects.create(
            trainer_full_name='Trainer Beta',
            trainer_username='tr_beta',
            trainer_email='beta@apextech.edu',
            trainer_mobile='9222200002',
            trainer_password=hash_password('Trainer@123'),
            created_by_admin=self.admin,
            branch=self.branch_b,
            trainer_status='active',
            is_active=True,
        )

        # Students (2 in Branch A, 1 in Branch B)
        self.student_a1 = StudentProfile.objects.create(
            student_fullname='Student A1',
            student_username='stu_a1',
            student_email='a1@apextech.edu',
            student_password=hash_password('Student@123'),
            created_by_admin=self.admin,
            branch=self.branch_a,
            is_active=True,
        )
        self.student_a2 = StudentProfile.objects.create(
            student_fullname='Student A2',
            student_username='stu_a2',
            student_email='a2@apextech.edu',
            student_password=hash_password('Student@123'),
            created_by_admin=self.admin,
            branch=self.branch_a,
            is_active=True,
        )
        self.student_b1 = StudentProfile.objects.create(
            student_fullname='Student B1',
            student_username='stu_b1',
            student_email='b1@apextech.edu',
            student_password=hash_password('Student@123'),
            created_by_admin=self.admin,
            branch=self.branch_b,
            is_active=True,
        )

        # Courses & Batches
        self.course_py = CourseCurriculum.objects.create(
            course_title='Python Full Stack',
            course_duration='12 Weeks',
            course_status='published',
            created_by_admin=self.admin,
        )
        self.batch_a = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            batch_title='Hyd Python Morning',
            start_time=time(9, 0),
            end_time=time(11, 0),
            batch_days='mon_fri',
            total_batch_duration_in_sessions=30,
            batch_status='on_going',
            created_by_admin=self.admin,
        )
        self.batch_b = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_b,
            branch=self.branch_b,
            batch_title='Blr Python Evening',
            start_time=time(18, 0),
            end_time=time(20, 0),
            batch_days='daily',
            total_batch_duration_in_sessions=20,
            batch_status='completed',
            created_by_admin=self.admin,
        )
        BatchEnrollment.objects.create(batch=self.batch_a, student=self.student_a1, status='active', created_by_admin=self.admin)
        BatchEnrollment.objects.create(batch=self.batch_b, student=self.student_b1, status='completed', created_by_admin=self.admin)

        # Live Classes & Attendance
        self.lc_a = LiveClass.objects.create(
            batch=self.batch_a,
            session_title='Hyd Intro Session',
            scheduled_date=today,
            starting_time=time(9, 0),
            ending_time=time(11, 0),
            created_by=self.trainer_a,
            created_by_admin=self.admin,
            status='completed',
        )
        self.lc_b = LiveClass.objects.create(
            batch=self.batch_b,
            session_title='Blr Capstone Session',
            scheduled_date=today,
            starting_time=time(18, 0),
            ending_time=time(20, 0),
            created_by=self.trainer_b,
            created_by_admin=self.admin,
            status='completed',
        )
        Attendance.objects.create(
            live_class=self.lc_a,
            student=self.student_a1,
            total_attended_minutes=120,
            attendance_percentage=Decimal('100.00'),
            attendance_status='present',
            created_by_admin=self.admin,
        )
        Attendance.objects.create(
            live_class=self.lc_b,
            student=self.student_b1,
            total_attended_minutes=60,
            attendance_percentage=Decimal('50.00'),
            attendance_status='partial',
            created_by_admin=self.admin,
        )

    def _login_admin(self):
        client = Client()
        resp = client.post(reverse('admin_panel_login'), {
            'username': 'apex_admin',
            'password': 'Admin@123',
        })
        self.assertEqual(resp.status_code, 302)
        return client

    def _login_bm(self, username='bm_north'):
        client = Client()
        resp = client.post(reverse('branch_login'), {
            'username': username,
            'password': 'Manager@123',
        })
        self.assertEqual(resp.status_code, 302)
        return client

    def test_admin_dashboard_overall_and_branch_filter(self):
        overall = build_dashboard_analytics(self.admin, branch_id=None)['kpis']
        self.assertEqual(overall['total_branches'], 2)
        self.assertEqual(overall['total_trainers'], 2)
        self.assertEqual(overall['total_students'], 3)
        self.assertEqual(overall['completed_students'], 1)
        self.assertEqual(overall['total_batches'], 2)
        self.assertEqual(overall['sessions_conducted'], 2)
        self.assertEqual(overall['avg_attendance'], 75.0)
        self.assertEqual(overall['highest_attendance'], 100.0)
        self.assertEqual(overall['highest_attendance_student'], 'Student A1')
        self.assertEqual(overall['highest_attendance_branch'], 'Hyderabad North')
        self.assertEqual(overall['lowest_attendance'], 50.0)
        self.assertEqual(overall['lowest_attendance_student'], 'Student B1')
        self.assertEqual(overall['lowest_attendance_branch'], 'Bengaluru East')

        branch_a_kpis = build_dashboard_analytics(self.admin, branch_id=self.branch_a.branch_id)['kpis']
        self.assertEqual(branch_a_kpis['total_branches'], 1)
        self.assertEqual(branch_a_kpis['total_trainers'], 1)
        self.assertEqual(branch_a_kpis['total_students'], 2)
        self.assertEqual(branch_a_kpis['total_batches'], 1)
        self.assertEqual(branch_a_kpis['avg_attendance'], 100.0)

        client = self._login_admin()
        r_all = client.get(reverse('admin_panel_dashboard'))
        self.assertEqual(r_all.status_code, 200)
        r_filtered = client.get(f"{reverse('admin_panel_dashboard')}?branch={self.branch_a.branch_id}")
        self.assertEqual(r_filtered.status_code, 200)
        self.assertEqual(r_filtered.context['kpis']['total_students'], 2)

    def test_admin_student_transfer_preserves_history(self):
        client = self._login_admin()
        resp = client.post(reverse('admin_panel_student_transfer', args=[self.student_a1.student_id]), {
            'to_branch_id': str(self.branch_b.branch_id),
            'reason': 'Relocated to Bengaluru',
            'next': 'detail',
        })
        self.assertEqual(resp.status_code, 302)
        self.student_a1.refresh_from_db()
        self.assertEqual(self.student_a1.branch_id, self.branch_b.branch_id)
        self.assertEqual(StudentBranchTransfer.objects.filter(student=self.student_a1).count(), 1)
        # Enrollment & attendance records completely preserved
        self.assertTrue(BatchEnrollment.objects.filter(student=self.student_a1, batch=self.batch_a).exists())
        self.assertTrue(Attendance.objects.filter(student=self.student_a1, live_class=self.lc_a).exists())

    def test_admin_course_subcourse_and_topic_direct_flow(self):
        client = self._login_admin()
        # Add standalone subcourse directly (no parent course or auto-generated topics)
        resp_sc = client.post(reverse('admin_panel_courses'), {
            'action': 'create_subcourse',
            'subcourse_name': 'Docker Essentials',
        })
        self.assertEqual(resp_sc.status_code, 302)
        sc = SubCourse.objects.get(name='Docker Essentials')
        self.assertIsNone(sc.course)
        self.assertEqual(sc.topics.count(), 0)

        # Add 3 topics under the selected subcourse (orders 1, 2, 3)
        for title in ('Topic One', 'Topic Two', 'Topic Three'):
            resp_topic = client.post(reverse('admin_panel_courses'), {
                'action': 'create_topic',
                'subcourse_id': str(sc.subcourse_id),
                'topic_title': title,
            })
            self.assertEqual(resp_topic.status_code, 302)

        t2 = Topic.objects.get(title='Topic Two', subcourse=sc)
        self.assertEqual(t2.order, 2)

        # Delete middle topic -> remaining topics must re-sequence cleanly to 1, 2
        resp_del_topic = client.post(reverse('admin_panel_courses'), {
            'action': 'delete_topic',
            'topic_id': str(t2.topic_id),
        })
        self.assertEqual(resp_del_topic.status_code, 302)
        self.assertFalse(Topic.objects.filter(topic_id=t2.topic_id).exists())
        remaining_seq = list(Topic.objects.filter(subcourse=sc).order_by('order').values_list('title', 'order'))
        self.assertEqual(remaining_seq, [('Topic One', 1), ('Topic Three', 2)])

        # Deleting a built-in default topic stays deleted after reloading /admin-panel/courses/
        client.get(reverse('admin_panel_courses'))  # ensures default catalog seeded once
        default_sc = SubCourse.objects.filter(created_by_admin__isnull=True).first()
        default_topics = list(Topic.objects.filter(subcourse=default_sc).order_by('order'))
        first_default_topic = default_topics[0]
        client.post(reverse('admin_panel_courses'), {
            'action': 'delete_topic',
            'topic_id': str(first_default_topic.topic_id),
        })
        client.get(reverse('admin_panel_courses'))  # reload page must NOT resurrect it
        self.assertFalse(Topic.objects.filter(topic_id=first_default_topic.topic_id).exists())
        reseq_orders = list(Topic.objects.filter(subcourse=default_sc).order_by('order').values_list('order', flat=True))
        self.assertEqual(reseq_orders, list(range(1, len(default_topics))))

        # Delete custom subcourse cleanly
        resp_del_sc = client.post(reverse('admin_panel_courses'), {
            'action': 'delete_subcourse',
            'subcourse_id': str(sc.subcourse_id),
        })
        self.assertEqual(resp_del_sc.status_code, 302)
        self.assertFalse(SubCourse.objects.filter(subcourse_id=sc.subcourse_id).exists())

    def test_branch_manager_strict_cross_branch_isolation(self):
        client_a = self._login_bm('bm_north')

        # Dashboard shows ONLY Branch A counts
        r_dash = client_a.get(reverse('branch_dashboard'))
        self.assertEqual(r_dash.status_code, 200)
        self.assertEqual(r_dash.context['kpis']['total_students'], 2)
        self.assertEqual(r_dash.context['kpis']['total_trainers'], 1)
        self.assertEqual(r_dash.context['kpis']['total_batches'], 1)

        # Cross-branch URL tampering MUST return 404
        self.assertEqual(client_a.get(reverse('branch_student_detail', args=[self.student_b1.student_id])).status_code, 404)
        self.assertEqual(client_a.post(reverse('branch_student_edit', args=[self.student_b1.student_id]), {
            'student_fullname': 'Hacked Name', 'student_email': 'b1@apextech.edu',
        }).status_code, 404)
        self.assertEqual(client_a.get(reverse('branch_trainer_detail', args=[self.trainer_b.trainer_id])).status_code, 404)
        self.assertEqual(client_a.get(reverse('branch_batch_detail', args=[self.batch_b.batch_id])).status_code, 404)
        self.assertEqual(client_a.post(reverse('branch_batch_edit', args=[self.batch_b.batch_id]), {
            'batch_title': 'Tampered Batch',
        }).status_code, 404)

        # Cannot allocate Branch B student to Branch A batch
        client_a.post(reverse('branch_allocate_students', args=[self.batch_a.batch_id]), {
            'student_ids': [str(self.student_b1.student_id)],
        })
        self.assertFalse(BatchEnrollment.objects.filter(batch=self.batch_a, student=self.student_b1).exists())

        # Adding a student as BM A ignores any injected branch_id and locks to Branch A
        client_a.post(reverse('branch_students'), {
            'student_fullname': 'New North Student',
            'student_username': 'new_north_st',
            'student_email': 'newnorth@apextech.edu',
            'student_password': 'Password@123',
            'branch_id': str(self.branch_b.branch_id),  # tampered
        })
        created_st = StudentProfile.objects.get(student_username='new_north_st')
        self.assertEqual(created_st.branch_id, self.branch_a.branch_id)

        # Cross-branch deactivate tampering returns 404
        self.assertEqual(client_a.post(reverse('branch_student_status', args=[self.student_b1.student_id]), {
            'is_active': 'false',
        }).status_code, 404)

        # Branch Manager can deactivate own branch student -> moves to deactivated_student_items
        r_deact = client_a.post(reverse('branch_student_status', args=[created_st.student_id]), {
            'is_active': 'false',
        })
        self.assertEqual(r_deact.status_code, 302)
        created_st.refresh_from_db()
        self.assertFalse(created_st.is_active)
        r_list = client_a.get(reverse('branch_students'))
        self.assertEqual(len(r_list.context['deactivated_student_items']), 1)
        self.assertEqual(r_list.context['deactivated_student_items'][0]['student'].student_id, created_st.student_id)
        self.assertTrue(all(x['student'].student_id != created_st.student_id for x in r_list.context['active_student_items']))

        # Reactivate moves student back to active_student_items
        client_a.post(reverse('branch_student_status', args=[created_st.student_id]), {'is_active': 'true'})
        created_st.refresh_from_db()
        self.assertTrue(created_st.is_active)

    def test_student_enrolled_ongoing_completed_and_unallocated_subcourses(self):
        sc_html = SubCourse.objects.create(name='HTML Track', created_by_admin=self.admin)
        sc_css = SubCourse.objects.create(name='CSS Track', created_by_admin=self.admin)
        sc_django = SubCourse.objects.create(name='Django Track', created_by_admin=self.admin)

        # Register student via Admin selecting 3 enrolled subcourses (without batch yet)
        admin_client = self._login_admin()
        r_reg = admin_client.post(reverse('admin_panel_students'), {
            'student_fullname': 'Tracked Student',
            'student_username': 'tracked_st',
            'student_email': 'tracked@apextech.edu',
            'student_password': 'Password@123',
            'branch_id': str(self.branch_a.branch_id),
            'enrolled_subcourse_ids': [str(sc_html.subcourse_id), str(sc_css.subcourse_id), str(sc_django.subcourse_id)],
        })
        self.assertEqual(r_reg.status_code, 302)
        st = StudentProfile.objects.get(student_username='tracked_st')
        self.assertEqual(st.enrolled_subcourses.count(), 3)

        # Before batch allocation -> all 3 are Unallocated
        r_list1 = admin_client.get(reverse('admin_panel_students'))
        self.assertEqual(r_list1.status_code, 200)
        entry1 = next(x for x in r_list1.context['active_student_items'] if x['student'].student_id == st.student_id)
        self.assertEqual([s['name'] for s in entry1['ongoing_subcourses']], [])
        self.assertEqual([s['name'] for s in entry1['completed_subcourses']], [])
        self.assertEqual([s['name'] for s in entry1['unallocated_subcourses']], ['CSS Track', 'Django Track', 'HTML Track'])

        # Map HTML (completed via activated topic) & CSS (ongoing) to ongoing batch_a and enroll student
        html_topic = Topic.objects.create(subcourse=sc_html, title='HTML Basics', order=1)
        bs_html = BatchSubCourse.objects.create(batch=self.batch_a, subcourse=sc_html, is_completed=True)
        ActivatedTopic.objects.create(
            batch=self.batch_a,
            batch_subcourse=bs_html,
            topic=html_topic,
            activated_by=self.trainer_a,
        )
        BatchSubCourse.objects.create(batch=self.batch_a, subcourse=sc_css, is_completed=False)
        BatchEnrollment.objects.create(batch=self.batch_a, student=st, status='active', created_by_admin=self.admin)

        # Verify in Admin Students & Branch Students -> Ongoing=[CSS], Completed=[HTML], Unallocated=[Django]
        r_list2 = admin_client.get(reverse('admin_panel_students'))
        entry2 = next(x for x in r_list2.context['active_student_items'] if x['student'].student_id == st.student_id)
        self.assertEqual([s['name'] for s in entry2['ongoing_subcourses']], ['CSS Track'])
        self.assertEqual([s['name'] for s in entry2['completed_subcourses']], ['HTML Track'])
        self.assertEqual([s['name'] for s in entry2['unallocated_subcourses']], ['Django Track'])

        bm_client = self._login_bm('bm_north')
        r_bm_list = bm_client.get(reverse('branch_students'))
        self.assertEqual(r_bm_list.status_code, 200)
        bm_entry = next(x for x in r_bm_list.context['active_student_items'] if x['student'].student_id == st.student_id)
        self.assertEqual([s['name'] for s in bm_entry['ongoing_subcourses']], ['CSS Track'])
        self.assertEqual([s['name'] for s in bm_entry['completed_subcourses']], ['HTML Track'])
        self.assertEqual([s['name'] for s in bm_entry['unallocated_subcourses']], ['Django Track'])

        # Verify Branch Dashboard subcourse-wise pending & common multi-subcourse waiting students (branch-scoped!)
        sc_sql = SubCourse.objects.create(name='SQL Track', created_by_admin=self.admin)
        # Enroll student_a1 (Branch A) & st (Branch A) & student_b1 (Branch B) in Django + SQL (unallocated)
        self.student_a1.enrolled_subcourses.set([sc_django, sc_sql])
        st.enrolled_subcourses.add(sc_sql)  # st now waiting for Django + SQL (HTML done, CSS ongoing)
        self.student_b1.enrolled_subcourses.set([sc_django, sc_sql])  # Branch B -> must NOT appear in Branch A

        r_bm_dash = bm_client.get(reverse('branch_dashboard'))
        self.assertEqual(r_bm_dash.status_code, 200)
        demand = r_bm_dash.context['subcourse_demand']
        by_name = {r['name']: r for r in demand['subcourse_rows']}
        self.assertEqual(by_name['Django Track']['waiting_count'], 2)
        self.assertEqual(by_name['SQL Track']['waiting_count'], 2)
        self.assertEqual(by_name['CSS Track']['ongoing_count'], 2)
        self.assertEqual(by_name['CSS Track']['not_completed_count'], 2)
        self.assertNotIn('HTML Track', by_name)  # completed -> excluded from not-completed table

        # Common waiting group strictly has 2 Branch A students (Student A1 & Tracked Student) sharing Django + SQL
        self.assertEqual(len(demand['common_waiting_groups']), 1)
        grp = demand['common_waiting_groups'][0]
        self.assertEqual(grp['student_count'], 2)
        self.assertEqual(grp['subcourse_names'], ['Django Track', 'SQL Track'])
        self.assertEqual({s['full_name'] for s in grp['students']}, {'Student A1', 'Tracked Student'})

    def test_branch_ai_assistant_all_aspects_and_strict_branch_isolation(self):
        sc_py = SubCourse.objects.create(name='Python AI Track', created_by_admin=self.admin)
        sc_dj = SubCourse.objects.create(name='Django AI Track', created_by_admin=self.admin)
        self.student_a1.enrolled_subcourses.set([sc_py, sc_dj])
        self.student_a2.enrolled_subcourses.set([sc_py, sc_dj])
        self.student_b1.enrolled_subcourses.set([sc_py, sc_dj])  # Other branch — must never leak

        bm_client = self._login_bm('bm_north')
        r_page = bm_client.get(reverse('branch_ai_assistant'))
        self.assertEqual(r_page.status_code, 200)
        self.assertContains(r_page, 'Hyderabad North')

        def ask(q):
            resp = bm_client.post(
                reverse('branch_ai_send'),
                data={'query': q},
            )
            self.assertEqual(resp.status_code, 200)
            payload = resp.json()
            self.assertTrue(payload['ok'])
            return payload['assistant_message']

        # 1. Branch overview
        m_overview = ask('Give me a complete overview of my branch')
        self.assertIn('Hyderabad North', m_overview['content'])
        self.assertNotIn('Bengaluru East', str(m_overview))
        self.assertNotIn('Student B1', str(m_overview))

        # 2. Subcourse waiting & common multi-subcourse students
        m_wait = ask('Which subcourses have waiting students and common students for multiple subcourses?')
        self.assertEqual(m_wait['intent'], 'branch_subcourse_demand')
        self.assertIn('Python AI Track', str(m_wait))
        self.assertIn('Django AI Track', str(m_wait))
        self.assertIn('Student A1', str(m_wait))
        self.assertIn('Student A2', str(m_wait))
        self.assertNotIn('Student B1', str(m_wait))

        # 3. Attendance analytics (strictly Branch A: 100%, never Student B1's 50%)
        m_att = ask('Show branch attendance summary, highest & lowest attended students')
        self.assertEqual(m_att['intent'], 'attendance_analytics')
        self.assertIn('Student A1', str(m_att))
        self.assertNotIn('Student B1', str(m_att))

        # 4. Branch trainers & free time slots (strictly Trainer Alpha, never Trainer Beta)
        m_tr = ask('Compare my branch trainers and free time slots')
        self.assertIn('Trainer Alpha', str(m_tr))
        self.assertNotIn('Trainer Beta', str(m_tr))

        # 5. Branch students directory & subcourse tracking
        m_st = ask('Show all active and deactivated students in my branch')
        self.assertIn('Student A1', str(m_st))
        self.assertIn('Student A2', str(m_st))
        self.assertNotIn('Student B1', str(m_st))

    def test_trainer_schedule_conflict_detection(self):
        # Overlapping slot: trainer_a already has 09:00-11:00 mon_fri
        conflict = check_trainer_schedule_conflict(
            self.trainer_a.trainer_id, time(10, 0), time(12, 0), 'daily'
        )
        self.assertIsNotNone(conflict)
        self.assertEqual(conflict['batch_title'], 'Hyd Python Morning')

        # Non-overlapping slot: 14:00-16:00 mon_fri -> OK
        no_conflict = check_trainer_schedule_conflict(
            self.trainer_a.trainer_id, time(14, 0), time(16, 0), 'mon_fri'
        )
        self.assertIsNone(no_conflict)

        # POST creating conflicting batch via Branch Manager Panel is blocked
        client_a = self._login_bm('bm_north')
        client_a.post(reverse('branch_batches'), {
            'batch_title': 'Conflicting Morning Batch',
            'course_id': str(self.course_py.course_id),
            'trainer_id': str(self.trainer_a.trainer_id),
            'start_time': '10:00',
            'end_time': '12:00',
            'batch_days': 'mon_fri',
            'total_batch_duration_in_sessions': '20',
            'batch_status': 'on_going',
        })
        self.assertFalse(Batch.objects.filter(batch_title='Conflicting Morning Batch').exists())

    def test_admin_deactivation_cascades_to_branch_manager(self):
        client_a = self._login_bm('bm_north')
        self.assertEqual(client_a.get(reverse('branch_dashboard')).status_code, 200)

        deactivate_admin_cascade(self.admin)
        self.bm_a.refresh_from_db()
        self.assertFalse(self.bm_a.is_active)

        # Branch Manager immediately redirected to login
        r = client_a.get(reverse('branch_dashboard'))
        self.assertEqual(r.status_code, 302)
        self.assertIn('/branch/login/', r.url)

    def test_admin_batch_branch_trainer_schedules_and_shift(self):
        client = self._login_admin()

        # 1. Batches page exposes trainer_schedules with branch + existing timings
        resp = client.get(reverse('admin_panel_batches'))
        self.assertEqual(resp.status_code, 200)
        schedules = resp.context['trainer_schedules']
        tr_a_sched = next(s for s in schedules if s['trainer_id'] == str(self.trainer_a.trainer_id))
        self.assertEqual(tr_a_sched['branch_id'], str(self.branch_a.branch_id))
        self.assertEqual(len(tr_a_sched['batches']), 1)
        self.assertEqual(tr_a_sched['batches'][0]['batch_title'], 'Hyd Python Morning')

        # 2. Creating an overlapping batch for trainer_a is blocked
        client.post(reverse('admin_panel_batches'), {
            'branch_id': str(self.branch_a.branch_id),
            'trainer_id': str(self.trainer_a.trainer_id),
            'batch_title': 'Overlapping Admin Batch',
            'course_id': str(self.course_py.course_id),
            'start_time': '09:30',
            'end_time': '11:30',
            'batch_days': 'mon_fri',
            'total_batch_duration_in_sessions': '20',
            'batch_status': 'on_going',
        })
        self.assertFalse(Batch.objects.filter(batch_title='Overlapping Admin Batch').exists())

        # 3. Edit batch detail shows branches & excludes current batch from trainer_schedules
        resp_detail = client.get(reverse('admin_panel_batch_detail', args=[self.batch_a.batch_id]))
        self.assertEqual(resp_detail.status_code, 200)
        self.assertEqual(len(resp_detail.context['branches']), 2)
        tr_a_edit = next(s for s in resp_detail.context['trainer_schedules'] if s['trainer_id'] == str(self.trainer_a.trainer_id))
        self.assertEqual(len(tr_a_edit['batches']), 0)

        # 4. Shift batch_a from Branch A + Trainer A -> Branch B + Trainer B
        resp_shift = client.post(reverse('admin_panel_edit_batch', args=[self.batch_a.batch_id]), {
            'branch_id': str(self.branch_b.branch_id),
            'trainer_id': str(self.trainer_b.trainer_id),
            'batch_title': 'Shifted to Blr Batch',
            'course_id': str(self.course_py.course_id),
            'start_time': '14:00',
            'end_time': '16:00',
            'batch_days': 'mon_fri',
            'total_batch_duration_in_sessions': '30',
            'batch_status': 'on_going',
        })
        self.assertEqual(resp_shift.status_code, 302)
        self.batch_a.refresh_from_db()
        self.assertEqual(self.batch_a.branch_id, self.branch_b.branch_id)
        self.assertEqual(self.batch_a.trainer_id, self.trainer_b.trainer_id)
        self.assertEqual(self.batch_a.batch_title, 'Shifted to Blr Batch')

    def test_centralized_employee_manage_rbac_search_threshold_and_crud(self):
        # 1. Branch Manager / unauthenticated CANNOT access employee_manage
        bm_client = self._login_bm('bm_north')
        r_bm = bm_client.get(reverse('admin_panel_employee_manage'))
        self.assertEqual(r_bm.status_code, 302)
        self.assertIn('/admin-panel/login/', r_bm.url)

        # 2. Admin accesses employee_manage with <= 5 employees (2 BMs + 2 synced Trainers = 4 -> search hidden)
        client = self._login_admin()
        r1 = client.get(reverse('admin_panel_employee_manage'))
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(len(r1.context['all_employees']), 4)
        self.assertFalse(r1.context['show_dropdown_search'])

        # 3. Add 2 more employees -> total 6 (> 5) -> dropdown search automatically enabled!
        for idx in (1, 2):
            Employee.objects.create(
                created_by_admin=self.admin,
                branch=self.branch_a,
                full_name=f'Staff Member {idx}',
                username=f'staff_{idx}',
                email=f'staff{idx}@apextech.edu',
                password=hash_password('Staff@123'),
                designation='staff',
                is_active=True,
            )
        r2 = client.get(f"{reverse('admin_panel_employee_manage')}?employee_id={self.bm_a.employee_id}")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(r2.context['all_employees']), 6)
        self.assertTrue(r2.context['show_dropdown_search'])
        self.assertEqual(r2.context['selected_emp'].employee_id, self.bm_a.employee_id)
        self.assertIsNotNone(r2.context['emp_data']['branch_manager_module'])

        # 4. Perform HR CRUD operations for selected employee (task, leave, review, history)
        url = reverse('admin_panel_employee_manage')

        client.post(url, {
            'employee_id': str(self.bm_a.employee_id),
            'action': 'save_task',
            'title': 'Q4 Branch Audit',
            'category': 'project',
            'priority': 'high',
            'status': 'in_progress',
            'progress_pct': '60',
        })
        self.assertTrue(EmployeeTask.objects.filter(employee=self.bm_a, title='Q4 Branch Audit', category='project').exists())

        client.post(url, {
            'employee_id': str(self.bm_a.employee_id),
            'action': 'save_review',
            'review_period': 'Q4 2026',
            'rating': '4.8',
        })
        self.assertTrue(EmployeePerformanceReview.objects.filter(employee=self.bm_a, review_period='Q4 2026').exists())

        client.post(url, {
            'employee_id': str(self.bm_a.employee_id),
            'action': 'save_history',
            'event_type': 'promotion',
            'title': 'Promoted to Senior Branch Manager',
            'effective_date': '2026-12-13',
        })
        self.assertTrue(EmployeeWorkHistory.objects.filter(employee=self.bm_a, event_type='promotion').exists())

        # 5. Switch to a Trainer employee -> displays ALL ongoing batches' work history by default
        tr_emp = Employee.objects.get(trainer_profile=self.trainer_a)
        r_tr_default = client.get(f"{url}?employee_id={tr_emp.employee_id}&tab=history")
        self.assertEqual(r_tr_default.status_code, 200)
        self.assertTrue(r_tr_default.context['emp_data']['history_filter_active'])
        self.assertTrue(len(r_tr_default.context['emp_data']['history_feed']) >= 1)
        self.assertTrue(all(a['batch_id'] == str(self.batch_a.batch_id) for a in r_tr_default.context['emp_data']['history_feed']))

        # Select a particular Allocated/Ongoing batch -> filters strictly to that batch
        r_tr = client.get(f"{url}?employee_id={tr_emp.employee_id}&tab=history&batch_id={self.batch_a.batch_id}")
        self.assertEqual(r_tr.status_code, 200)
        self.assertTrue(r_tr.context['emp_data']['history_filter_active'])
        self.assertEqual(r_tr.context['selected_batch_id'], str(self.batch_a.batch_id))
        self.assertTrue(len(r_tr.context['emp_data']['history_feed']) >= 1)
        self.assertTrue(all(a['batch_id'] == str(self.batch_a.batch_id) for a in r_tr.context['emp_data']['history_feed']))

        # Switch to Trainer B (has only completed batch_b) -> default ongoing history is empty, completed filter shows full history
        tr_b_emp = Employee.objects.get(trainer_profile=self.trainer_b)
        r_tr_b_default = client.get(f"{url}?employee_id={tr_b_emp.employee_id}&tab=history")
        self.assertEqual(r_tr_b_default.status_code, 200)
        self.assertEqual(len(r_tr_b_default.context['emp_data']['history_feed']), 0)

        r_tr_comp = client.get(f"{url}?employee_id={tr_b_emp.employee_id}&tab=history&completed_batch_id=__all_completed__")
        self.assertEqual(r_tr_comp.status_code, 200)
        self.assertTrue(r_tr_comp.context['emp_data']['history_filter_active'])
        self.assertEqual(r_tr_comp.context['selected_completed_batch_id'], '__all_completed__')
        self.assertTrue(len(r_tr_comp.context['emp_data']['history_feed']) >= 1)
        self.assertTrue(all(a['batch_id'] == str(self.batch_b.batch_id) for a in r_tr_comp.context['emp_data']['history_feed']))

    def test_batch_deactivate_with_reason_reactivate_and_close_in_branch_and_admin(self):
        # --- 1. Branch Manager Panel ---
        bm_client = self._login_bm('bm_north')
        toggle_url = reverse('branch_batch_toggle_active', args=[self.batch_a.batch_id])
        close_url = reverse('branch_batch_close', args=[self.batch_a.batch_id])

        # Empty reason must be rejected
        resp_empty = bm_client.post(toggle_url, {'action': 'deactivate', 'deactivation_reason': '   '})
        self.assertEqual(resp_empty.status_code, 302)
        self.batch_a.refresh_from_db()
        self.assertTrue(self.batch_a.is_active)

        # Deactivate with valid reason -> stays in active_or_deactivated_records with reason, frees trainer slot
        resp_deact = bm_client.post(toggle_url, {'action': 'deactivate', 'deactivation_reason': 'Trainer on medical leave'})
        self.assertEqual(resp_deact.status_code, 302)
        self.batch_a.refresh_from_db()
        self.assertFalse(self.batch_a.is_active)
        self.assertEqual(self.batch_a.deactivation_reason, 'Trainer on medical leave')
        self.assertIsNotNone(self.batch_a.deactivated_at)

        # Trainer schedule conflict check ignores deactivated batch
        self.assertIsNone(
            check_trainer_schedule_conflict(
                self.trainer_a.trainer_id,
                self.batch_a.start_time,
                self.batch_a.end_time,
                self.batch_a.batch_days,
            )
        )

        # Branch Batches page shows deactivated batch in Active & Deactivated table, NOT in Completed table
        resp_list = bm_client.get(reverse('branch_batches'))
        self.assertEqual(resp_list.status_code, 200)
        act_ids = [r['batch'].batch_id for r in resp_list.context['active_or_deactivated_records']]
        comp_ids = [r['batch'].batch_id for r in resp_list.context['completed_batch_records']]
        self.assertIn(self.batch_a.batch_id, act_ids)
        self.assertNotIn(self.batch_a.batch_id, comp_ids)
        self.assertContains(resp_list, 'Trainer on medical leave')
        self.assertContains(resp_list, 'data-filter-status="deactivated"')

        # Cross-branch BM gets 404 when trying to toggle or close batch_a
        bm_east = self._login_bm('bm_east')
        self.assertEqual(bm_east.post(toggle_url, {'action': 'activate'}).status_code, 404)
        self.assertEqual(bm_east.post(close_url).status_code, 404)

        # Reactivate restores is_active=True and clears reason
        resp_react = bm_client.post(toggle_url, {'action': 'activate'})
        self.assertEqual(resp_react.status_code, 302)
        self.batch_a.refresh_from_db()
        self.assertTrue(self.batch_a.is_active)
        self.assertEqual(self.batch_a.deactivation_reason, '')
        self.assertIsNone(self.batch_a.deactivated_at)

        # Close / Complete moves batch_a to Completed Batches table only
        resp_close = bm_client.post(close_url)
        self.assertEqual(resp_close.status_code, 302)
        self.batch_a.refresh_from_db()
        self.assertEqual(self.batch_a.batch_status, 'completed')

        resp_after_close = bm_client.get(reverse('branch_batches'))
        act_ids_2 = [r['batch'].batch_id for r in resp_after_close.context['active_or_deactivated_records']]
        comp_ids_2 = [r['batch'].batch_id for r in resp_after_close.context['completed_batch_records']]
        self.assertNotIn(self.batch_a.batch_id, act_ids_2)
        self.assertIn(self.batch_a.batch_id, comp_ids_2)

        # --- 2. Admin Panel ---
        # Create a fresh ongoing batch to exercise Admin Panel deactivate (with reason), reactivate, and close
        admin_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Admin Evening Python',
            start_time=time(17, 0),
            end_time=time(19, 0),
            batch_days='mon_fri',
            batch_status='on_going',
            total_batch_duration_in_sessions=20,
            room_name='room-adm-eve',
        )
        admin_client = self._login_admin()
        adm_toggle_url = reverse('admin_panel_batch_toggle_active', args=[admin_batch.batch_id])
        adm_close_url = reverse('admin_panel_batch_close', args=[admin_batch.batch_id])

        # Empty reason rejected
        admin_client.post(adm_toggle_url, {'action': 'deactivate', 'deactivation_reason': ''})
        admin_batch.refresh_from_db()
        self.assertTrue(admin_batch.is_active)

        # Deactivate with reason
        admin_client.post(adm_toggle_url, {'action': 'deactivate', 'deactivation_reason': 'Festival holiday pause'})
        admin_batch.refresh_from_db()
        self.assertFalse(admin_batch.is_active)
        self.assertEqual(admin_batch.deactivation_reason, 'Festival holiday pause')

        resp_adm = admin_client.get(reverse('admin_panel_batches'))
        self.assertEqual(resp_adm.status_code, 200)
        adm_act_ids = [r['batch'].batch_id for r in resp_adm.context['active_or_deactivated_records']]
        adm_comp_ids = [r['batch'].batch_id for r in resp_adm.context['completed_batch_records']]
        self.assertIn(admin_batch.batch_id, adm_act_ids)
        self.assertNotIn(admin_batch.batch_id, adm_comp_ids)
        self.assertIn(self.batch_a.batch_id, adm_comp_ids)
        self.assertNotIn(self.batch_a.batch_id, adm_act_ids)
        self.assertContains(resp_adm, 'Festival holiday pause')

        # Reactivate from Admin Panel
        admin_client.post(adm_toggle_url, {'action': 'activate'})
        admin_batch.refresh_from_db()
        self.assertTrue(admin_batch.is_active)
        self.assertEqual(admin_batch.deactivation_reason, '')

        # Close from Admin Panel -> moves to Completed table
        admin_client.post(adm_close_url)
        admin_batch.refresh_from_db()
        self.assertEqual(admin_batch.batch_status, 'completed')

        resp_adm_2 = admin_client.get(reverse('admin_panel_batches'))
        adm_act_ids_2 = [r['batch'].batch_id for r in resp_adm_2.context['active_or_deactivated_records']]
        adm_comp_ids_2 = [r['batch'].batch_id for r in resp_adm_2.context['completed_batch_records']]
        self.assertNotIn(admin_batch.batch_id, adm_act_ids_2)
        self.assertIn(admin_batch.batch_id, adm_comp_ids_2)

    def test_branch_batch_delete_allowed_only_before_first_session_starts(self):
        bm_north = self._login_bm('bm_north')
        bm_east = self._login_bm('bm_east')

        # 1. Existing batch_a already has a completed LiveClass -> CANNOT be deleted
        resp_blocked = bm_north.post(reverse('branch_batch_delete', args=[self.batch_a.batch_id]))
        self.assertEqual(resp_blocked.status_code, 302)
        self.assertTrue(Batch.objects.filter(batch_id=self.batch_a.batch_id).exists())

        # 2. Fresh batch with NO started sessions (only a scheduled session with actual_start_time=None)
        fresh_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Unstarted Batch',
            start_time=time(16, 0),
            end_time=time(17, 30),
            batch_days='mon_fri',
            batch_status='started_soon',
            total_batch_duration_in_sessions=15,
            room_name='room-unstarted',
        )
        scheduled_lc = LiveClass.objects.create(
            batch=fresh_batch,
            created_by=self.trainer_a,
            created_by_admin=self.admin,
            session_title='Planned Session 1',
            scheduled_date=date.today() + timedelta(days=1),
            starting_time=time(16, 0),
            ending_time=time(17, 30),
            status='scheduled',
        )

        # Cross-branch BM gets 404 and batch stays intact
        resp_other = bm_east.post(reverse('branch_batch_delete', args=[fresh_batch.batch_id]))
        self.assertEqual(resp_other.status_code, 404)
        self.assertTrue(Batch.objects.filter(batch_id=fresh_batch.batch_id).exists())

        # Branch Batches view marks fresh_batch as can_delete=True and batch_a as can_delete=False
        resp_list = bm_north.get(reverse('branch_batches'))
        self.assertEqual(resp_list.status_code, 200)
        by_id = {r['batch'].batch_id: r for r in resp_list.context['active_or_deactivated_records']}
        self.assertTrue(by_id[fresh_batch.batch_id]['can_delete'])
        self.assertFalse(by_id[self.batch_a.batch_id]['can_delete'])

        # 3. Once the first session starts (status='active' or actual_start_time set), deletion MUST be blocked
        scheduled_lc.status = 'active'
        scheduled_lc.actual_start_time = timezone.now()
        scheduled_lc.save(update_fields=['status', 'actual_start_time'])

        resp_active_blocked = bm_north.post(reverse('branch_batch_delete', args=[fresh_batch.batch_id]))
        self.assertEqual(resp_active_blocked.status_code, 302)
        self.assertTrue(Batch.objects.filter(batch_id=fresh_batch.batch_id).exists())

        # 4. A brand-new batch with no started sessions CAN be deleted cleanly
        deletable_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Deletable Unstarted Batch',
            start_time=time(18, 0),
            end_time=time(19, 30),
            batch_days='mon_fri',
            batch_status='started_soon',
            total_batch_duration_in_sessions=10,
            room_name='room-del-ok',
        )
        resp_del = bm_north.post(reverse('branch_batch_delete', args=[deletable_batch.batch_id]))
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(Batch.objects.filter(batch_id=deletable_batch.batch_id).exists())

    def test_completed_batch_is_strictly_read_only_in_branch_and_admin(self):
        # self.batch_b is already status='completed' in Branch B
        bm_east = self._login_bm('bm_east')
        admin_client = self._login_admin()

        # 1. Branch Panel GET -> read-only view (no edit/allocate/drop UI)
        r_bm = bm_east.get(reverse('branch_batch_detail', args=[self.batch_b.batch_id]))
        self.assertEqual(r_bm.status_code, 200)
        self.assertContains(r_bm, 'Read-Only')
        self.assertNotContains(r_bm, 'id="editBranchBatchModal"')
        self.assertNotContains(r_bm, 'Allocate Selected Student(s)')
        self.assertNotContains(r_bm, 'Drop student')

        # 2. Branch Panel POST mutations -> all blocked
        orig_title = self.batch_b.batch_title
        orig_enr_count = BatchEnrollment.objects.filter(batch=self.batch_b, status='active').count()

        bm_east.post(reverse('branch_batch_edit', args=[self.batch_b.batch_id]), {'batch_title': 'Hacked Title'})
        bm_east.post(reverse('branch_allocate_students', args=[self.batch_b.batch_id]), {'student_ids': [str(self.student_b1.student_id)]})
        bm_east.post(reverse('branch_remove_student', args=[self.batch_b.batch_id, self.student_b1.student_id]))
        bm_east.post(reverse('branch_batch_toggle_active', args=[self.batch_b.batch_id]), {'action': 'deactivate', 'deactivation_reason': 'Should fail'})

        self.batch_b.refresh_from_db()
        self.assertEqual(self.batch_b.batch_title, orig_title)
        self.assertTrue(self.batch_b.is_active)
        self.assertEqual(BatchEnrollment.objects.filter(batch=self.batch_b, status='active').count(), orig_enr_count)

        # 3. Admin Panel GET -> read-only view (no edit/allocate/remove/schedule UI)
        r_adm = admin_client.get(reverse('admin_panel_batch_detail', args=[self.batch_b.batch_id]))
        self.assertEqual(r_adm.status_code, 200)
        self.assertContains(r_adm, 'Read-Only')
        self.assertNotContains(r_adm, 'id="editBatchModal"')
        self.assertNotContains(r_adm, 'id="scheduleSessionModal"')
        self.assertNotContains(r_adm, 'Allocate Selected Student(s)')
        self.assertNotContains(r_adm, 'Remove student')

        # 4. Admin Panel POST mutations -> all blocked
        orig_lc_count = LiveClass.objects.filter(batch=self.batch_b).count()
        admin_client.post(reverse('admin_panel_edit_batch', args=[self.batch_b.batch_id]), {'batch_title': 'Admin Hacked Title'})
        admin_client.post(reverse('admin_panel_allocate_students', args=[self.batch_b.batch_id]), {'student_ids': [str(self.student_a1.student_id)]})
        admin_client.post(reverse('admin_panel_remove_student', args=[self.batch_b.batch_id, self.student_b1.student_id]))
        admin_client.post(reverse('admin_panel_schedule_session', args=[self.batch_b.batch_id]), {
            'session_title': 'Should Not Create',
            'scheduled_date': date.today().isoformat(),
            'starting_time': '10:00',
            'ending_time': '11:00',
        })
        admin_client.post(reverse('admin_panel_batch_toggle_active', args=[self.batch_b.batch_id]), {'action': 'deactivate', 'deactivation_reason': 'Should fail'})

        self.batch_b.refresh_from_db()
        self.assertEqual(self.batch_b.batch_title, orig_title)
        self.assertTrue(self.batch_b.is_active)
        self.assertEqual(LiveClass.objects.filter(batch=self.batch_b).count(), orig_lc_count)
        self.assertEqual(BatchEnrollment.objects.filter(batch=self.batch_b, status='active').count(), orig_enr_count)

    def test_allocate_students_filters_by_uncompleted_batch_subcourses(self):
        # Create 3 subcourses: Python, Django, React
        sc_py = SubCourse.objects.create(name='PyCore', created_by_admin=self.admin)
        sc_dj = SubCourse.objects.create(name='DjangoPro', created_by_admin=self.admin)
        sc_react = SubCourse.objects.create(name='ReactUI', created_by_admin=self.admin)

        # Past completed batch in Branch A covering PyCore + DjangoPro
        past_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Completed PyDj Batch',
            start_time=time(7, 0),
            end_time=time(8, 30),
            batch_days='mon_fri',
            batch_status='completed',
            room_name='room-past-pydj',
        )
        BatchSubCourse.objects.create(batch=past_batch, subcourse=sc_py, is_completed=True)
        BatchSubCourse.objects.create(batch=past_batch, subcourse=sc_dj, is_completed=True)

        # Ongoing batch covering ONLY PyCore (marked completed subcourse)
        py_only_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='PyCore Done Batch',
            start_time=time(13, 0),
            end_time=time(14, 0),
            batch_days='mon_fri',
            batch_status='on_going',
            room_name='room-py-only',
        )
        BatchSubCourse.objects.create(batch=py_only_batch, subcourse=sc_py, is_completed=True)

        # Student 1 (student_a1): enrolled in PyCore + DjangoPro, ALREADY completed BOTH -> EXCLUDED
        self.student_a1.enrolled_subcourses.set([sc_py, sc_dj])
        BatchEnrollment.objects.create(batch=past_batch, student=self.student_a1, status='completed', created_by_admin=self.admin)

        # Student 2 (student_a2): enrolled in PyCore + DjangoPro, completed PyCore ONLY -> ELIGIBLE (1/2: DjangoPro)
        self.student_a2.enrolled_subcourses.set([sc_py, sc_dj])
        BatchEnrollment.objects.create(batch=py_only_batch, student=self.student_a2, status='active', created_by_admin=self.admin)

        # Student 3: enrolled ONLY in ReactUI (unrelated to PyCore+DjangoPro) -> EXCLUDED
        st_react_only = StudentProfile.objects.create(
            student_fullname='React Only Student',
            student_username='st_react_only',
            student_email='reactonly@apextech.edu',
            student_password=hash_password('Student@123'),
            created_by_admin=self.admin,
            branch=self.branch_a,
            is_active=True,
        )
        st_react_only.enrolled_subcourses.set([sc_react])

        # Student 4: legacy student with NO enrolled_subcourses set, completed nothing -> ELIGIBLE (2/2: PyCore, DjangoPro)
        st_legacy = StudentProfile.objects.create(
            student_fullname='Legacy Unenrolled Student',
            student_username='st_legacy',
            student_email='legacy@apextech.edu',
            student_password=hash_password('Student@123'),
            created_by_admin=self.admin,
            branch=self.branch_a,
            is_active=True,
        )

        # New target batch covering [PyCore, DjangoPro]
        new_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='New PyDj Batch',
            start_time=time(16, 0),
            end_time=time(18, 0),
            batch_days='mon_fri',
            batch_status='started_soon',
            room_name='room-new-pydj',
        )
        BatchSubCourse.objects.create(batch=new_batch, subcourse=sc_py)
        BatchSubCourse.objects.create(batch=new_batch, subcourse=sc_dj)

        # 1. Check Branch Panel batch detail eligible student list & badges
        bm_north = self._login_bm('bm_north')
        r_bm = bm_north.get(reverse('branch_batch_detail', args=[new_batch.batch_id]))
        self.assertEqual(r_bm.status_code, 200)
        bm_avail = {s['student_id']: s for s in r_bm.context['available_students']}
        self.assertNotIn(self.student_a1.student_id, bm_avail)
        self.assertNotIn(st_react_only.student_id, bm_avail)
        self.assertIn(self.student_a2.student_id, bm_avail)
        self.assertIn(st_legacy.student_id, bm_avail)

        self.assertEqual(bm_avail[self.student_a2.student_id]['not_completed_count'], 1)
        self.assertEqual(bm_avail[self.student_a2.student_id]['batch_subcourse_total'], 2)
        self.assertEqual(
            [sc['name'] for sc in bm_avail[self.student_a2.student_id]['not_completed_subcourses']],
            ['DjangoPro'],
        )
        self.assertEqual(bm_avail[st_legacy.student_id]['not_completed_count'], 2)
        self.assertContains(r_bm, '1/2 Not Completed')
        self.assertContains(r_bm, '2/2 Not Completed')
        self.assertContains(r_bm, 'DjangoPro')

        # 2. Direct POST attempting to allocate ineligible student_a1 is rejected by backend
        bm_north.post(reverse('branch_allocate_students', args=[new_batch.batch_id]), {
            'student_ids': [str(self.student_a1.student_id)],
        })
        self.assertFalse(BatchEnrollment.objects.filter(batch=new_batch, student=self.student_a1).exists())

        # Direct POST allocating eligible student_a2 succeeds
        bm_north.post(reverse('branch_allocate_students', args=[new_batch.batch_id]), {
            'student_ids': [str(self.student_a2.student_id)],
        })
        self.assertTrue(BatchEnrollment.objects.filter(batch=new_batch, student=self.student_a2, status='active').exists())

        # 3. Check Admin Panel batch detail applies the exact same eligibility filter & badges
        admin_client = self._login_admin()
        r_adm = admin_client.get(reverse('admin_panel_batch_detail', args=[new_batch.batch_id]))
        self.assertEqual(r_adm.status_code, 200)
        adm_avail = {s['student_id']: s for s in r_adm.context['available_students']}
        self.assertNotIn(self.student_a1.student_id, adm_avail)
        self.assertNotIn(st_react_only.student_id, adm_avail)
        self.assertIn(st_legacy.student_id, adm_avail)
        self.assertEqual(adm_avail[st_legacy.student_id]['not_completed_count'], 2)
        self.assertContains(r_adm, '2/2 Not Completed')

        # Admin POST trying to allocate ineligible student_a1 is blocked
        admin_client.post(reverse('admin_panel_allocate_students', args=[new_batch.batch_id]), {
            'student_ids': [str(self.student_a1.student_id)],
        })
        self.assertFalse(BatchEnrollment.objects.filter(batch=new_batch, student=self.student_a1).exists())

    def test_move_student_between_batches_incomplete_and_completed_with_logs(self):
        # Create destination active batches in Branch A and Branch B
        dest_batch_a = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Hyd Python Evening',
            start_time=time(17, 0),
            end_time=time(19, 0),
            batch_days='mon_fri',
            batch_status='on_going',
            room_name='room-hyd-eve',
        )
        dest_batch_b = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_b,
            branch=self.branch_b,
            created_by_admin=self.admin,
            batch_title='Blr DS Revision Batch',
            start_time=time(17, 0),
            end_time=time(19, 0),
            batch_days='mon_fri',
            batch_status='on_going',
            room_name='room-blr-rev',
        )

        bm_north = self._login_bm('bm_north')
        bm_east = self._login_bm('bm_east')
        admin_client = self._login_admin()

        # --- 1. Incomplete Batch Move (Branch Manager) ---
        move_url_a = reverse('branch_move_student', args=[self.batch_a.batch_id, self.student_a1.student_id])

        # Empty reason rejected
        bm_north.post(move_url_a, {'target_batch_id': str(dest_batch_a.batch_id), 'reason': '   '})
        self.assertFalse(BatchEnrollment.objects.filter(batch=dest_batch_a, student=self.student_a1).exists())

        # Cross-branch BM gets 404
        self.assertEqual(
            bm_east.post(move_url_a, {'target_batch_id': str(dest_batch_a.batch_id), 'reason': 'Unauthorized'}).status_code,
            404,
        )

        # Valid mid-batch move -> enrolled in dest_batch_a, marked 'dropped' in incomplete batch_a, logged!
        resp_m1 = bm_north.post(move_url_a, {
            'target_batch_id': str(dest_batch_a.batch_id),
            'reason': 'Evening timing suits college schedule',
        })
        self.assertEqual(resp_m1.status_code, 302)
        self.assertTrue(BatchEnrollment.objects.filter(batch=dest_batch_a, student=self.student_a1, status='active').exists())
        src_enr = BatchEnrollment.objects.get(batch=self.batch_a, student=self.student_a1)
        self.assertEqual(src_enr.status, 'dropped')

        log_1 = StudentBatchTransferLog.objects.filter(student=self.student_a1, from_batch=self.batch_a, to_batch=dest_batch_a).first()
        self.assertIsNotNone(log_1)
        self.assertEqual(log_1.move_type, 'mid_batch_move')
        self.assertEqual(log_1.reason, 'Evening timing suits college schedule')

        # Source batch detail shows student_a1 under Dropped Students + Batch Movement Log
        r_src = bm_north.get(reverse('branch_batch_detail', args=[self.batch_a.batch_id]))
        self.assertEqual(r_src.status_code, 200)
        self.assertIn(self.student_a1.student_id, [e.student_id for e in r_src.context['dropped_enrollments']])
        self.assertNotIn(self.student_a1.student_id, [e.student_id for e in r_src.context['active_enrollments']])
        self.assertContains(r_src, 'Dropped Students')
        self.assertContains(r_src, 'Evening timing suits college schedule')

        # Destination batch detail & Student detail both display the transfer log
        r_dst = bm_north.get(reverse('branch_batch_detail', args=[dest_batch_a.batch_id]))
        self.assertContains(r_dst, 'Moved In')
        self.assertContains(r_dst, 'Evening timing suits college schedule')

        r_st = bm_north.get(reverse('branch_student_detail', args=[self.student_a1.student_id]))
        self.assertContains(r_st, 'Batch Movement Log')
        self.assertContains(r_st, 'Evening timing suits college schedule')

        # --- 2. Completed Batch Move (Branch Manager) ---
        # batch_b is completed with student_b1 active -> single unified list, Move allowed, NOT dropped!
        r_comp_before = bm_east.get(reverse('branch_batch_detail', args=[self.batch_b.batch_id]))
        self.assertEqual(r_comp_before.status_code, 200)
        self.assertEqual(len(r_comp_before.context['dropped_enrollments']), 0)
        self.assertIn(self.student_b1.student_id, [e.student_id for e in r_comp_before.context['active_enrollments']])
        self.assertContains(r_comp_before, 'Move')

        move_url_b = reverse('branch_move_student', args=[self.batch_b.batch_id, self.student_b1.student_id])
        resp_m2 = bm_east.post(move_url_b, {
            'target_batch_id': str(dest_batch_b.batch_id),
            'reason': 'Re-attending for revision after completion',
        })
        self.assertEqual(resp_m2.status_code, 302)
        self.assertTrue(BatchEnrollment.objects.filter(batch=dest_batch_b, student=self.student_b1, status='active').exists())
        # Completed batch enrollment MUST NOT be marked dropped — stays in single completed list
        comp_enr = BatchEnrollment.objects.get(batch=self.batch_b, student=self.student_b1)
        self.assertNotEqual(comp_enr.status, 'dropped')

        log_2 = StudentBatchTransferLog.objects.filter(student=self.student_b1, from_batch=self.batch_b, to_batch=dest_batch_b).first()
        self.assertIsNotNone(log_2)
        self.assertEqual(log_2.move_type, 'post_completion_move')
        self.assertEqual(log_2.reason, 'Re-attending for revision after completion')

        # --- 3. Admin Panel Move (Incomplete Batch) + Admin Student Detail Log ---
        BatchEnrollment.objects.get_or_create(
            batch=self.batch_a, student=self.student_a2, defaults={'status': 'active', 'created_by_admin': self.admin}
        )
        adm_move_url = reverse('admin_panel_move_student', args=[self.batch_a.batch_id, self.student_a2.student_id])
        resp_m3 = admin_client.post(adm_move_url, {
            'target_batch_id': str(dest_batch_a.batch_id),
            'reason': 'Admin approved batch shift',
        })
        self.assertEqual(resp_m3.status_code, 302)
        self.assertTrue(BatchEnrollment.objects.filter(batch=dest_batch_a, student=self.student_a2, status='active').exists())
        self.assertEqual(BatchEnrollment.objects.get(batch=self.batch_a, student=self.student_a2).status, 'dropped')

        r_adm_st = admin_client.get(reverse('admin_panel_student_detail', args=[self.student_a2.student_id]))
        self.assertEqual(r_adm_st.status_code, 200)
        self.assertContains(r_adm_st, 'Admin approved batch shift')

    def test_batch_status_changes_reflect_in_student_allocations_and_subcourse_tracking(self):
        sc_py = SubCourse.objects.create(name='PySync', created_by_admin=self.admin)
        self.student_a1.enrolled_subcourses.set([sc_py])
        BatchSubCourse.objects.create(batch=self.batch_a, subcourse=sc_py, is_completed=False)

        bm_north = self._login_bm('bm_north')
        admin_client = self._login_admin()
        bm_st_url = reverse('branch_student_detail', args=[self.student_a1.student_id])
        adm_st_url = reverse('admin_panel_student_detail', args=[self.student_a1.student_id])

        # 1. Active On Going -> shows Active • On Going and PySync is Ongoing
        r1 = bm_north.get(bm_st_url)
        self.assertContains(r1, 'Active &bull; On Going')
        self.assertEqual([s['name'] for s in r1.context['subcourse_tracking']['ongoing']], ['PySync'])

        # 2. Deactivate batch -> shows Deactivated + reason in both Branch & Admin Student Detail, and PySync leaves Ongoing -> Unallocated
        bm_north.post(reverse('branch_batch_toggle_active', args=[self.batch_a.batch_id]), {
            'action': 'deactivate',
            'deactivation_reason': 'Paused for lab upgrade',
        })
        r2_bm = bm_north.get(bm_st_url)
        r2_adm = admin_client.get(adm_st_url)
        self.assertContains(r2_bm, 'Deactivated')
        self.assertContains(r2_bm, 'Paused for lab upgrade')
        self.assertContains(r2_adm, 'Deactivated')
        self.assertContains(r2_adm, 'Paused for lab upgrade')
        self.assertEqual(r2_bm.context['subcourse_tracking']['ongoing'], [])
        self.assertEqual([s['name'] for s in r2_bm.context['subcourse_tracking']['unallocated']], ['PySync'])

        # 3. Reactivate batch -> returns to Active • On Going and PySync returns to Ongoing
        bm_north.post(reverse('branch_batch_toggle_active', args=[self.batch_a.batch_id]), {'action': 'activate'})
        r3_bm = bm_north.get(bm_st_url)
        self.assertContains(r3_bm, 'Active &bull; On Going')
        self.assertEqual([s['name'] for s in r3_bm.context['subcourse_tracking']['ongoing']], ['PySync'])

        # 4. Close / Complete batch -> BatchEnrollment status synced to 'completed', shows Completed in both panels, PySync moves to Completed
        bm_north.post(reverse('branch_batch_close', args=[self.batch_a.batch_id]))
        enr = BatchEnrollment.objects.get(batch=self.batch_a, student=self.student_a1)
        self.assertEqual(enr.status, 'completed')

        r4_bm = bm_north.get(bm_st_url)
        r4_adm = admin_client.get(adm_st_url)
        self.assertContains(r4_bm, 'Completed')
        self.assertContains(r4_adm, 'Completed')
        self.assertEqual([s['name'] for s in r4_bm.context['subcourse_tracking']['completed']], ['PySync'])
        self.assertEqual(r4_bm.context['subcourse_tracking']['ongoing'], [])

    def test_student_deactivation_and_activation_status_in_batches_and_logs(self):
        bm_north = self._login_bm('bm_north')
        admin_client = self._login_admin()

        # 1. Branch Manager deactivates student_a1 -> log recorded & batch shows Deactivated
        bm_north.post(reverse('branch_student_status', args=[self.student_a1.student_id]), {
            'is_active': 'false',
            'reason': 'Temporary medical break',
            'next': 'detail',
        })
        self.student_a1.refresh_from_db()
        self.assertFalse(self.student_a1.is_active)

        logs_1 = list(StudentStatusLog.objects.filter(student=self.student_a1))
        self.assertEqual(len(logs_1), 1)
        self.assertEqual(logs_1[0].action, 'deactivated')
        self.assertEqual(logs_1[0].acted_by_role, 'Branch Manager')
        self.assertEqual(logs_1[0].reason, 'Temporary medical break')

        # Branch Batch Detail & Admin Batch Detail both display student_a1 as Deactivated + log
        r_bm_batch = bm_north.get(reverse('branch_batch_detail', args=[self.batch_a.batch_id]))
        self.assertEqual(r_bm_batch.status_code, 200)
        self.assertContains(r_bm_batch, 'Deactivated')
        self.assertContains(r_bm_batch, 'Temporary medical break')

        r_adm_batch = admin_client.get(reverse('admin_panel_batch_detail', args=[self.batch_a.batch_id]))
        self.assertEqual(r_adm_batch.status_code, 200)
        self.assertContains(r_adm_batch, 'Deactivated')
        self.assertContains(r_adm_batch, 'Temporary medical break')

        # Student Detail shows Student Deactivated badge + log entry
        r_bm_st = bm_north.get(reverse('branch_student_detail', args=[self.student_a1.student_id]))
        self.assertContains(r_bm_st, 'Student Deactivated')
        self.assertContains(r_bm_st, 'Activation &amp; Deactivation Log')
        self.assertContains(r_bm_st, 'Temporary medical break')

        # 2. Branch Manager reactivates student_a1 -> second log entry ('activated') recorded
        bm_north.post(reverse('branch_student_status', args=[self.student_a1.student_id]), {
            'is_active': 'true',
            'reason': 'Returned to classes',
            'next': 'detail',
        })
        self.student_a1.refresh_from_db()
        self.assertTrue(self.student_a1.is_active)

        actions_bm = list(
            StudentStatusLog.objects.filter(student=self.student_a1).values_list('action', flat=True)
        )
        self.assertEqual(actions_bm, ['activated', 'deactivated'])

        # 3. Admin Panel deactivate & reactivate also records both logs
        admin_client.post(reverse('admin_panel_student_status', args=[self.student_a1.student_id]), {
            'is_active': 'false',
            'reason': 'Admin fee hold',
        })
        admin_client.post(reverse('admin_panel_student_status', args=[self.student_a1.student_id]), {
            'is_active': 'true',
            'reason': 'Fee cleared',
        })
        all_logs = list(
            StudentStatusLog.objects.filter(student=self.student_a1).values_list('action', 'acted_by_role', 'reason')
        )
        self.assertEqual(len(all_logs), 4)
        self.assertEqual(
            set(all_logs),
            {
                ('deactivated', 'Branch Manager', 'Temporary medical break'),
                ('activated', 'Branch Manager', 'Returned to classes'),
                ('deactivated', 'Institute Admin', 'Admin fee hold'),
                ('activated', 'Institute Admin', 'Fee cleared'),
            },
        )

        r_adm_st = admin_client.get(reverse('admin_panel_student_detail', args=[self.student_a1.student_id]))
        self.assertContains(r_adm_st, 'Admin fee hold')
        self.assertContains(r_adm_st, 'Fee cleared')

    def test_trainer_batch_detail_matches_branch_layout_shows_completed_students_without_allocate_or_move(self):
        # Log in as Trainer A (ongoing batch_a) and Trainer B (completed batch_b with completed enrollment)
        tr_a_client = Client()
        r_login_a = tr_a_client.post(reverse('trainer_login'), {
            'username': self.trainer_a.trainer_username,
            'password': 'Trainer@123',
        })
        self.assertEqual(r_login_a.status_code, 302)

        r_ongoing = tr_a_client.get(reverse('trainer_batch_details', args=[self.batch_a.batch_id]))
        self.assertEqual(r_ongoing.status_code, 200)
        self.assertContains(r_ongoing, 'Students Allocated')
        self.assertContains(r_ongoing, 'Sessions Completed')
        self.assertContains(r_ongoing, 'Avg Duration / Session')
        self.assertContains(r_ongoing, 'Approx. End Date')
        self.assertContains(r_ongoing, 'Avg Attendance Rate')
        self.assertContains(r_ongoing, 'Batch Subcourses &amp; Completed Topics')
        self.assertContains(r_ongoing, 'Recent Batch Sessions &amp; Duration Records')
        self.assertContains(r_ongoing, 'Student-Wise Attendance Summary')
        self.assertContains(r_ongoing, 'Batch Student Movement Log')
        self.assertContains(r_ongoing, self.student_a1.student_fullname)
        # Must NOT show Activation/Deactivation Log, Allocate Branch Students, or Move button for Trainer
        self.assertNotContains(r_ongoing, 'Student Activation / Deactivation Log')
        self.assertNotContains(r_ongoing, 'Allocate Branch Students')
        self.assertNotContains(r_ongoing, 'Move Student to Another Batch')
        self.assertNotContains(r_ongoing, 'move-branch-student-btn')

        # Mark batch_b enrollment as 'completed' and verify completed batch STILL displays students for Trainer B
        BatchEnrollment.objects.filter(batch=self.batch_b, student=self.student_b1).update(status='completed')
        tr_b_client = Client()
        r_login_b = tr_b_client.post(reverse('trainer_login'), {
            'username': self.trainer_b.trainer_username,
            'password': 'Trainer@123',
        })
        self.assertEqual(r_login_b.status_code, 302)

        r_comp = tr_b_client.get(reverse('trainer_batch_details', args=[self.batch_b.batch_id]))
        self.assertEqual(r_comp.status_code, 200)
        self.assertContains(r_comp, 'Enrolled Students at Completion (1)')
        self.assertContains(r_comp, self.student_b1.student_fullname)
        self.assertEqual(len(r_comp.context['active_enrollments']), 1)
        self.assertEqual(len(r_comp.context['student_attendance_summary']), 1)
        self.assertNotContains(r_comp, 'Allocate Branch Students')
        self.assertNotContains(r_comp, 'Move Student to Another Batch')
        self.assertNotContains(r_comp, 'Conduct Live Session')

    def test_trainer_reports_status_categories_chart_scroll_and_summary_filters(self):
        # Give trainer_a 1 active (batch_a), 1 deactivated, and 1 completed batch
        deact_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Paused Python Batch',
            start_time=time(14, 0),
            end_time=time(15, 0),
            batch_days='mon_fri',
            batch_status='on_going',
            is_active=False,
            deactivation_reason='Temporarily paused',
            room_name='room-rep-deact',
        )
        comp_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Completed Python Batch',
            start_time=time(16, 0),
            end_time=time(17, 0),
            batch_days='mon_fri',
            batch_status='completed',
            is_active=True,
            room_name='room-rep-comp',
        )
        BatchEnrollment.objects.create(
            batch=comp_batch, student=self.student_a1, status='completed', created_by_admin=self.admin
        )

        tr_client = Client()
        r_login = tr_client.post(reverse('trainer_login'), {
            'username': self.trainer_a.trainer_username,
            'password': 'Trainer@123',
        })
        self.assertEqual(r_login.status_code, 302)

        resp = tr_client.get(reverse('trainer_reports'))
        self.assertEqual(resp.status_code, 200)

        by_id = {str(x['batch'].batch_id): x for x in resp.context['batch_summaries']}
        self.assertEqual(by_id[str(self.batch_a.batch_id)]['status_category'], 'active')
        self.assertEqual(by_id[str(deact_batch.batch_id)]['status_category'], 'deactivated')
        self.assertEqual(by_id[str(comp_batch.batch_id)]['status_category'], 'completed')
        self.assertEqual(by_id[str(comp_batch.batch_id)]['enrolled_count'], 1)

        chart_items = resp.context['chart_data']['items']
        self.assertEqual({it['status'] for it in chart_items}, {'active', 'deactivated', 'completed'})

        self.assertContains(resp, 'id="attendanceChartScrollWrap"')
        self.assertContains(resp, 'id="chartStatusFilterBar"')
        self.assertContains(resp, 'id="chartBatchSelect"')
        self.assertContains(resp, 'id="summaryStatusFilterBar"')
        self.assertContains(resp, 'id="summaryBatchSelect"')
        self.assertContains(resp, 'Active Batches')
        self.assertContains(resp, 'Deactivated Batches')
        self.assertContains(resp, 'Completed Batches')

    def test_student_dashboard_completed_batches_and_enter_classroom_details(self):
        # Enroll student_a1 into a completed batch whose BatchEnrollment.status == 'completed'
        comp_batch = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            branch=self.branch_a,
            created_by_admin=self.admin,
            batch_title='Python Alumni Completed Batch',
            start_time=time(7, 0),
            end_time=time(8, 30),
            batch_days='mon_fri',
            batch_status='completed',
            room_name='room-st-comp',
        )
        BatchEnrollment.objects.create(
            batch=comp_batch, student=self.student_a1, status='completed', created_by_admin=self.admin
        )
        BatchEnrollment.objects.create(
            batch=comp_batch, student=self.student_a2, status='completed', created_by_admin=self.admin
        )

        st_client = Client()
        r_login = st_client.post(reverse('student_login'), {
            'username': self.student_a1.student_username,
            'password': 'Student@123',
        })
        self.assertEqual(r_login.status_code, 302)

        # 1. Dashboard separates ongoing vs completed batches cleanly
        r_dash = st_client.get(reverse('student_dashboard'))
        self.assertEqual(r_dash.status_code, 200)
        act_ids = [b.batch_id for b in r_dash.context['active_enrolled_batches']]
        comp_ids = [b.batch_id for b in r_dash.context['completed_batches']]
        self.assertIn(self.batch_a.batch_id, act_ids)
        self.assertNotIn(comp_batch.batch_id, act_ids)
        self.assertIn(comp_batch.batch_id, comp_ids)
        self.assertContains(r_dash, 'Completed Batches (1)')
        self.assertContains(r_dash, 'Python Alumni Completed Batch')
        self.assertContains(r_dash, reverse('student_batch_details', args=[comp_batch.batch_id]))

        # 2. Clicking Enter Classroom on the completed batch opens full batch details (HTTP 200, classmates preserved)
        r_detail = st_client.get(reverse('student_batch_details', args=[comp_batch.batch_id]))
        self.assertEqual(r_detail.status_code, 200)
        self.assertTrue(r_detail.context['is_completed_batch'])
        self.assertContains(r_detail, 'Completed Batch:')
        self.assertContains(r_detail, 'Python Alumni Completed Batch')
        self.assertContains(r_detail, self.student_a2.student_fullname)
        self.assertContains(r_detail, 'Your Attendance')

    def test_date_filter_on_trainer_and_branch_student_attendance_summaries(self):
        # Create two completed sessions on distinct dates with distinct attendance percentages
        d_old = date.today() - timedelta(days=20)
        d_new = date.today() - timedelta(days=2)

        lc_old = LiveClass.objects.create(
            batch=self.batch_a,
            created_by=self.trainer_a,
            created_by_admin=self.admin,
            session_title='Older Session',
            scheduled_date=d_old,
            starting_time=time(9, 0),
            ending_time=time(10, 0),
            status='completed',
        )
        lc_new = LiveClass.objects.create(
            batch=self.batch_a,
            created_by=self.trainer_a,
            created_by_admin=self.admin,
            session_title='Recent Session',
            scheduled_date=d_new,
            starting_time=time(9, 0),
            ending_time=time(10, 0),
            status='completed',
        )
        Attendance.objects.create(
            live_class=lc_old,
            student=self.student_a1,
            created_by_admin=self.admin,
            total_attended_minutes=0,
            attendance_percentage=Decimal('0.00'),
            attendance_status='absent',
        )
        Attendance.objects.create(
            live_class=lc_new,
            student=self.student_a1,
            created_by_admin=self.admin,
            total_attended_minutes=60,
            attendance_percentage=Decimal('100.00'),
            attendance_status='present',
        )

        # 1. Trainer Batch Detail date filter
        tr_client = Client()
        tr_client.post(reverse('trainer_login'), {
            'username': self.trainer_a.trainer_username,
            'password': 'Trainer@123',
        })
        r_tr = tr_client.get(
            f"{reverse('trainer_batch_details', args=[self.batch_a.batch_id])}?att_from={d_new.isoformat()}&att_to={d_new.isoformat()}"
        )
        self.assertEqual(r_tr.status_code, 200)
        tr_row = next(x for x in r_tr.context['student_attendance_summary'] if x['student'].student_id == self.student_a1.student_id)
        self.assertEqual(tr_row['attended'], 1)
        self.assertEqual(tr_row['total_classes'], 1)
        self.assertEqual(tr_row['avg_pct'], 100.0)
        self.assertContains(r_tr, 'name="att_from"')

        # 2. Branch Batch Detail date filter
        bm_client = self._login_bm('bm_north')
        r_bm_b = bm_client.get(
            f"{reverse('branch_batch_detail', args=[self.batch_a.batch_id])}?att_from={d_old.isoformat()}&att_to={d_old.isoformat()}"
        )
        self.assertEqual(r_bm_b.status_code, 200)
        bm_b_row = next(x for x in r_bm_b.context['student_attendance_summary'] if x['student'].student_id == self.student_a1.student_id)
        self.assertEqual(bm_b_row['attended'], 0)
        self.assertEqual(bm_b_row['total_classes'], 1)
        self.assertEqual(bm_b_row['avg_pct'], 0.0)

        # 3. Branch Attendance Tab Student-Wise Attendance date filter
        r_bm_att_new = bm_client.get(
            f"{reverse('branch_attendance')}?att_from={d_new.isoformat()}&att_to={d_new.isoformat()}"
        )
        self.assertEqual(r_bm_att_new.status_code, 200)
        st_rows_new = r_bm_att_new.context['student_att_summary']
        self.assertEqual(len(st_rows_new), 1)
        self.assertEqual(st_rows_new[0]['student_id'], self.student_a1.student_id)
        self.assertEqual(round(float(st_rows_new[0]['avg_pct']), 1), 100.0)
        self.assertEqual(st_rows_new[0]['attended'], 1)

        r_bm_att_old = bm_client.get(
            f"{reverse('branch_attendance')}?att_from={d_old.isoformat()}&att_to={d_old.isoformat()}"
        )
        self.assertEqual(r_bm_att_old.status_code, 200)
        st_rows_old = r_bm_att_old.context['student_att_summary']
        self.assertEqual(len(st_rows_old), 1)
        self.assertEqual(round(float(st_rows_old[0]['avg_pct']), 1), 0.0)
        self.assertEqual(st_rows_old[0]['attended'], 0)

    def test_student_username_and_password_displayed_in_admin_and_branch_panels(self):
        admin_client = self._login_admin()
        bm_client = self._login_bm('bm_north')

        # 1. Admin creates a student -> encrypted_password stored and shown in Admin & Branch tabs
        r_create_adm = admin_client.post(reverse('admin_panel_students'), {
            'student_fullname': 'Cred Admin Student',
            'student_username': 'cred_adm_st',
            'student_email': 'cred_adm_st@test.edu',
            'student_password': 'AdmPass!2026',
            'branch_id': str(self.branch_a.branch_id),
        })
        self.assertEqual(r_create_adm.status_code, 302)
        st_adm = StudentProfile.objects.get(student_username='cred_adm_st')
        self.assertEqual(st_adm.decrypted_password, 'AdmPass!2026')

        r_adm_list = admin_client.get(reverse('admin_panel_students'))
        self.assertEqual(r_adm_list.status_code, 200)
        self.assertContains(r_adm_list, 'Username &amp; Password')
        self.assertContains(r_adm_list, 'cred_adm_st')
        self.assertContains(r_adm_list, 'data-raw="AdmPass!2026"')

        # 2. Branch Manager creates a student -> encrypted_password stored and shown in Branch & Admin tabs
        r_create_bm = bm_client.post(reverse('branch_students'), {
            'student_fullname': 'Cred Branch Student',
            'student_username': 'cred_bm_st',
            'student_email': 'cred_bm_st@test.edu',
            'student_password': 'BmPass!2026',
        })
        self.assertEqual(r_create_bm.status_code, 302)
        st_bm = StudentProfile.objects.get(student_username='cred_bm_st')
        self.assertEqual(st_bm.decrypted_password, 'BmPass!2026')

        r_bm_list = bm_client.get(reverse('branch_students'))
        self.assertEqual(r_bm_list.status_code, 200)
        self.assertContains(r_bm_list, 'Username &amp; Password')
        self.assertContains(r_bm_list, 'cred_bm_st')
        self.assertContains(r_bm_list, 'data-raw="BmPass!2026"')
        self.assertContains(r_bm_list, 'data-raw="AdmPass!2026"')

        # 3. Password edits in Branch & Admin panels keep encrypted_password synced
        bm_client.post(reverse('branch_student_edit', args=[st_bm.student_id]), {
            'student_fullname': 'Cred Branch Student',
            'student_email': 'cred_bm_st@test.edu',
            'student_password': 'BmUpdated!99',
        })
        st_bm.refresh_from_db()
        self.assertEqual(st_bm.decrypted_password, 'BmUpdated!99')
        self.assertContains(bm_client.get(reverse('branch_students')), 'data-raw="BmUpdated!99"')

        admin_client.post(reverse('admin_panel_student_edit', args=[st_adm.student_id]), {
            'student_fullname': 'Cred Admin Student',
            'student_email': 'cred_adm_st@test.edu',
            'branch_id': str(self.branch_a.branch_id),
            'student_password': 'AdmUpdated!88',
        })
        st_adm.refresh_from_db()
        self.assertEqual(st_adm.decrypted_password, 'AdmUpdated!88')
        self.assertContains(admin_client.get(reverse('admin_panel_students')), 'data-raw="AdmUpdated!88"')

        # 4. Legacy student without encrypted_password shows fallback, then auto-backfills on login
        self.assertEqual(self.student_a1.encrypted_password, '')
        self.assertContains(bm_client.get(reverse('branch_students')), 'Set / View via Edit')
        st_client = Client()
        r_login = st_client.post(reverse('student_login'), {
            'username': self.student_a1.student_username,
            'password': 'Student@123',
        })
        self.assertEqual(r_login.status_code, 302)
        self.student_a1.refresh_from_db()
        self.assertEqual(self.student_a1.decrypted_password, 'Student@123')

    def test_dynamic_subscription_plans_and_details_from_db(self):
        from admin_meet.models import (
            SubscriptionPlan,
            SubscriptionPlanDetails,
            SubscriptionRequest,
            SuperAdminProfile,
        )
        from admin_meet.subscription_utils import activate_admin_cascade

        # 1. Verify all 4 seeded plans + 1-to-1 details exist in DB
        self.assertEqual(SubscriptionPlan.objects.count(), 4)
        self.assertEqual(SubscriptionPlanDetails.objects.count(), 4)
        plan_names = list(SubscriptionPlan.objects.order_by('display_order').values_list('name', flat=True))
        self.assertEqual(plan_names, ['Free Trial Subscription', 'Plan 1', 'Plan 2', 'Plan 3'])

        # 2. Public portal displays plans & details dynamically from DB
        r_portal = self.client.get(reverse('portal_home'))
        self.assertEqual(r_portal.status_code, 200)
        self.assertContains(r_portal, 'Free Trial Subscription')
        self.assertContains(r_portal, 'Monthly Plan')
        self.assertContains(r_portal, '6-Month Plan')
        self.assertContains(r_portal, 'Yearly Plan')
        self.assertContains(r_portal, '₹1,999')

        # 3. Super Admin updates Plan 1 details via UI -> reflects live on Portal, Admin Subscription & Billing
        sa = SuperAdminProfile.objects.create(
            full_name='Test Super Admin',
            username='sa_plans_test',
            email='sa_plans_test@test.edu',
            password=hash_password('Super@123'),
            is_active=True,
        )
        sa_client = Client()
        r_sa_login = sa_client.post(reverse('superadmin_login'), {
            'username': sa.username,
            'password': 'Super@123',
        })
        self.assertEqual(r_sa_login.status_code, 302)

        r_plans_page = sa_client.get(reverse('superadmin_subscription_plans'))
        self.assertEqual(r_plans_page.status_code, 200)
        self.assertContains(r_plans_page, 'Dynamic Subscription Plans')

        plan1 = SubscriptionPlan.objects.get(code='monthly')
        r_save = sa_client.post(reverse('superadmin_save_subscription_plan_details', args=[plan1.plan_id]), {
            'plan_name': 'Plan 1',
            'display_order': 2,
            'title': 'Starter Pro Monthly',
            'badge_text': 'Plan 1 • Updated',
            'price': 2499,
            'currency_symbol': '₹',
            'billing_period_label': '/ month',
            'duration_days': 45,
            'duration_label': '45 Days',
            'features': 'Custom Dynamic Feature A\nPriority WhatsApp Support',
            'button_text': 'Subscribe Starter Pro (₹2,499)',
            'button_icon': 'bi-bag-check',
            'accent_theme': 'secondary',
        })
        self.assertEqual(r_save.status_code, 302)

        # Portal reflects updated DB details immediately
        r_portal2 = self.client.get(reverse('portal_home'))
        self.assertContains(r_portal2, 'Starter Pro Monthly')
        self.assertContains(r_portal2, '₹2,499')
        self.assertContains(r_portal2, 'Custom Dynamic Feature A')
        self.assertContains(r_portal2, '45 Days')

        # Admin subscription page reflects updated DB details
        admin_client = self._login_admin()
        r_adm_sub = admin_client.get(reverse('admin_panel_subscription'))
        self.assertEqual(r_adm_sub.status_code, 200)
        self.assertContains(r_adm_sub, 'Starter Pro Monthly')
        self.assertContains(r_adm_sub, 'Custom Dynamic Feature A')

        # Public subscription request picks up live DB price (2499)
        r_sub = self.client.post(reverse('submit_subscription'), {
            'subscriber_name': 'Dynamic Academy',
            'mobile': '9988776655',
            'email': 'dynamic@academy.edu',
            'location': 'Hyderabad',
            'purpose': 'Training',
            'subscription_type': 'monthly',
        })
        self.assertEqual(r_sub.status_code, 302)
        req = SubscriptionRequest.objects.get(email='dynamic@academy.edu')
        self.assertEqual(req.plan_price, 2499)

        # activate_admin_cascade uses live DB price & duration_days (45 days)
        activate_admin_cascade(self.admin, plan_code='monthly', renew_mode='renew')
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.subscription_price, 2499)
        self.assertEqual((self.admin.subscription_end_date - self.admin.subscription_start_date).days, 45)

        # 4. Super Admin creates a brand-new 5th plan and toggles visibility
        r_new = sa_client.post(reverse('superadmin_create_subscription_plan'), {
            'name': 'Plan 4',
            'code': 'quarterly',
            'display_order': 5,
            'title': 'Quarterly Plan',
            'badge_text': 'Plan 4 • New',
            'price': 3499,
            'currency_symbol': '₹',
            'billing_period_label': '/ 3 months',
            'duration_days': 90,
            'duration_label': '90 Days',
            'features': 'Quarterly Feature 1\nQuarterly Feature 2',
            'button_text': 'Subscribe Quarterly (₹3,499)',
            'accent_theme': 'primary',
        })
        self.assertEqual(r_new.status_code, 302)
        self.assertContains(self.client.get(reverse('portal_home')), 'Quarterly Plan')

        plan4 = SubscriptionPlan.objects.get(code='quarterly')
        sa_client.post(reverse('superadmin_toggle_subscription_plan', args=[plan4.plan_id]))
        self.assertNotContains(self.client.get(reverse('portal_home')), 'Quarterly Plan')

    def test_admin_dashboard_branch_chart_counts_only_active_entities(self):
        # Create an inactive trainer, deactivated student, completed batch (new course), and deactivated batch in Branch A
        extra_course = CourseCurriculum.objects.create(
            course_title='Completed Only Course',
            course_status='published',
            created_by_admin=self.admin,
        )
        TrainerProfile.objects.create(
            trainer_full_name='Inactive Trainer A',
            trainer_username='tr_inactive_a',
            trainer_password=hash_password('Trainer@123'),
            trainer_mobile='9000011199',
            trainer_email='tr_inactive_a@apextech.edu',
            created_by_admin=self.admin,
            branch=self.branch_a,
            trainer_status='inactive',
            is_active=False,
        )
        StudentProfile.objects.create(
            student_fullname='Deactivated Student A',
            student_username='stu_deact_a',
            student_email='deact_a@apextech.edu',
            student_password=hash_password('Student@123'),
            created_by_admin=self.admin,
            branch=self.branch_a,
            is_active=False,
        )
        # Second active batch in Branch A (same course) + student_a1 enrolled in BOTH active batches
        batch_a2 = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            batch_title='Batch A2 Active',
            batch_status='on_going',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        BatchEnrollment.objects.create(batch=batch_a2, student=self.student_a1, status='active')

        # Completed batch in Branch A on extra_course -> must NOT count in active batches or active courses
        Batch.objects.create(
            course=extra_course,
            trainer=self.trainer_a,
            batch_title='Batch A Completed',
            batch_status='completed',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        # Deactivated batch in Branch A on extra_course -> must NOT count in active batches or active courses
        Batch.objects.create(
            course=extra_course,
            trainer=self.trainer_a,
            batch_title='Batch A Deactivated',
            batch_status='on_going',
            is_active=False,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )

        admin_client = self._login_admin()
        r_dash = admin_client.get(reverse('admin_panel_dashboard'))
        self.assertEqual(r_dash.status_code, 200)
        self.assertContains(r_dash, 'Unique Active Students')
        self.assertContains(r_dash, 'Active Trainers')
        self.assertContains(r_dash, 'Active Batches')

        payload = r_dash.context['chart_payload']
        idx_a = payload['branch_labels'].index(self.branch_a.branch_name)
        # Branch A: 1 active trainer (inactive excluded), 2 unique active students (deactivated excluded, multi-batch student counted once),
        # 2 active batches (completed & deactivated excluded), 1 active course (completed/deactivated extra_course excluded)
        self.assertEqual(payload['branch_trainers'][idx_a], 1)
        self.assertEqual(payload['branch_students'][idx_a], 2)
        self.assertEqual(payload['branch_batches'][idx_a], 2)
        self.assertEqual(payload['branch_courses'][idx_a], 1)

    def test_completed_students_requires_all_enrolled_subcourses_completed(self):
        sc1 = SubCourse.objects.create(name='SC Comp 1', created_by_admin=self.admin, is_active=True)
        sc2 = SubCourse.objects.create(name='SC Comp 2', created_by_admin=self.admin, is_active=True)

        # Enroll student_a1 in both sc1 and sc2
        self.student_a1.enrolled_subcourses.set([sc1, sc2])

        # Batch 1 completes sc1, while sc2 is still unallocated -> must NOT be counted as completed
        b_done1 = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            batch_title='Done SC1 Batch',
            batch_status='completed',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        BatchSubCourse.objects.create(batch=b_done1, subcourse=sc1, is_completed=True)
        BatchEnrollment.objects.create(batch=b_done1, student=self.student_a1, status='completed')

        kpis_a = build_dashboard_analytics(self.admin, branch_id=self.branch_a.branch_id)['kpis']
        self.assertEqual(kpis_a['completed_students'], 0)

        # Allocate sc2 to an ongoing batch -> still has 1 ongoing subcourse -> must NOT be counted
        b_ong2 = Batch.objects.create(
            course=self.course_py,
            trainer=self.trainer_a,
            batch_title='Ongoing SC2 Batch',
            batch_status='on_going',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        bsc2 = BatchSubCourse.objects.create(batch=b_ong2, subcourse=sc2, is_completed=False)
        enr2 = BatchEnrollment.objects.create(batch=b_ong2, student=self.student_a1, status='active')

        kpis_a2 = build_dashboard_analytics(self.admin, branch_id=self.branch_a.branch_id)['kpis']
        self.assertEqual(kpis_a2['completed_students'], 0)

        # Complete sc2 batch -> all enrolled subcourses completed (0 ongoing, 0 unallocated) -> counted as 1!
        bsc2.is_completed = True
        bsc2.save(update_fields=['is_completed'])
        b_ong2.batch_status = 'completed'
        b_ong2.save(update_fields=['batch_status'])
        enr2.status = 'completed'
        enr2.save(update_fields=['status'])

        kpis_a3 = build_dashboard_analytics(self.admin, branch_id=self.branch_a.branch_id)['kpis']
        self.assertEqual(kpis_a3['completed_students'], 1)

    def test_student_panel_daylight_ui_profile_and_single_question_exam(self):
        st_client = Client()
        r_login = st_client.post(reverse('student_login'), {
            'username': self.student_a1.student_username,
            'password': 'Student@123',
        })
        self.assertEqual(r_login.status_code, 302)

        # 1. Dashboard renders top navbar, mobile half-circle radial menu, and link to student_profile
        r_dash = st_client.get(reverse('student_dashboard'))
        self.assertEqual(r_dash.status_code, 200)
        self.assertContains(r_dash, 'sp-topbar')
        self.assertContains(r_dash, 'spRadialDock')
        self.assertContains(r_dash, reverse('student_profile'))

        # 2. Student Profile & Portfolio GET & POST update
        r_prof = st_client.get(reverse('student_profile'))
        self.assertEqual(r_prof.status_code, 200)
        self.assertContains(r_prof, self.student_a1.student_fullname)
        self.assertContains(r_prof, 'Skills &amp; Subcourse Mastery')

        r_prof_post = st_client.post(reverse('student_profile'), {
            'reference': 'Python & Django Full Stack Trainee',
        })
        self.assertEqual(r_prof_post.status_code, 302)
        self.student_a1.refresh_from_db()
        self.assertEqual(self.student_a1.reference, 'Python & Django Full Stack Trainee')

        # 3. Single-question 3x5 palette on student_take_exam + real POST grading
        sc = SubCourse.objects.create(name='DRF Quiz SC', created_by_admin=self.admin, is_active=True)
        topic = Topic.objects.create(subcourse=sc, title='Serializers Quiz', order=1)
        bsc = BatchSubCourse.objects.create(batch=self.batch_a, subcourse=sc, is_completed=False)
        act = ActivatedTopic.objects.create(batch=self.batch_a, batch_subcourse=bsc, topic=topic, activated_by=self.trainer_a)

        r_exam = st_client.get(reverse('student_take_exam', args=[act.activation_id]))
        self.assertEqual(r_exam.status_code, 200)
        self.assertContains(r_exam, 'sp-exam-workspace')
        self.assertContains(r_exam, 'sp-q-grid')
        self.assertEqual(len(r_exam.context['questions']), 15)

        post_data = {f'q_{q.question_id}': q.correct_option for q in r_exam.context['questions']}
        r_sub = st_client.post(reverse('student_take_exam', args=[act.activation_id]), post_data)
        self.assertEqual(r_sub.status_code, 302)

        r_rev = st_client.get(reverse('student_take_exam', args=[act.activation_id]))
        self.assertEqual(r_rev.status_code, 200)
        self.assertContains(r_rev, 'data-exam-mode="review"')
        self.assertContains(r_rev, '15 / 15')

    def test_branch_student_allocate_batch_filtered_by_ongoing_alive_subcourses(self):
        sc_py = SubCourse.objects.create(name='Alive Python SC', created_by_admin=self.admin, is_active=True)
        sc_dj = SubCourse.objects.create(name='Completed Django SC', created_by_admin=self.admin, is_active=True)
        sc_sql = SubCourse.objects.create(name='Alive SQL SC', created_by_admin=self.admin, is_active=True)

        # 1. Ongoing active batch in Branch A: sc_py alive (False), sc_dj completed (True)
        b_ongoing_mixed = Batch.objects.create(
            course=self.batch_a.course,
            trainer=self.trainer_a,
            batch_title='Ongoing Mixed Batch',
            batch_status='on_going',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        BatchSubCourse.objects.create(batch=b_ongoing_mixed, subcourse=sc_py, is_completed=False)
        BatchSubCourse.objects.create(batch=b_ongoing_mixed, subcourse=sc_dj, is_completed=True)

        # 2. Ongoing active batch in Branch A with ALL subcourses completed -> must be excluded
        b_ongoing_all_done = Batch.objects.create(
            course=self.batch_a.course,
            trainer=self.trainer_a,
            batch_title='Ongoing All Done Batch',
            batch_status='on_going',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        BatchSubCourse.objects.create(batch=b_ongoing_all_done, subcourse=sc_py, is_completed=True)

        # 3. Completed batch in Branch A with uncompleted subcourse -> must be excluded
        b_completed = Batch.objects.create(
            course=self.batch_a.course,
            trainer=self.trainer_a,
            batch_title='Completed Branch Batch',
            batch_status='completed',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        BatchSubCourse.objects.create(batch=b_completed, subcourse=sc_py, is_completed=False)

        # 4. Started-soon batch in Branch A -> must be excluded
        b_soon = Batch.objects.create(
            course=self.batch_a.course,
            trainer=self.trainer_a,
            batch_title='Soon Branch Batch',
            batch_status='started_soon',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        BatchSubCourse.objects.create(batch=b_soon, subcourse=sc_py, is_completed=False)

        # 5. Deactivated ongoing batch in Branch A -> must be excluded
        b_deact = Batch.objects.create(
            course=self.batch_a.course,
            trainer=self.trainer_a,
            batch_title='Deactivated Ongoing Batch',
            batch_status='on_going',
            is_active=False,
            created_by_admin=self.admin,
            branch=self.branch_a,
        )
        BatchSubCourse.objects.create(batch=b_deact, subcourse=sc_py, is_completed=False)

        # 6. Ongoing active batch in Branch B -> must be excluded for Branch A manager
        b_other_branch = Batch.objects.create(
            course=self.batch_a.course,
            trainer=self.trainer_b,
            batch_title='Branch B Ongoing Batch',
            batch_status='on_going',
            is_active=True,
            created_by_admin=self.admin,
            branch=self.branch_b,
        )
        BatchSubCourse.objects.create(batch=b_other_branch, subcourse=sc_sql, is_completed=False)

        bm_client = self._login_bm('bm_north')
        resp = bm_client.get(reverse('branch_students'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="reg-branch-batch-select"')
        self.assertContains(resp, 'id="branch-allocatable-batches-data"')

        allocatable = resp.context['allocatable_ongoing_batches']
        by_id = {row['batch_id']: row for row in allocatable}
        self.assertIn(str(b_ongoing_mixed.batch_id), by_id)
        self.assertNotIn(str(b_ongoing_all_done.batch_id), by_id)
        self.assertNotIn(str(b_completed.batch_id), by_id)
        self.assertNotIn(str(b_soon.batch_id), by_id)
        self.assertNotIn(str(b_deact.batch_id), by_id)
        self.assertNotIn(str(b_other_branch.batch_id), by_id)

        # Only alive (is_completed=False) subcourse appears under b_ongoing_mixed
        alive_ids = [sc['subcourse_id'] for sc in by_id[str(b_ongoing_mixed.batch_id)]['alive_subcourses']]
        self.assertEqual(alive_ids, [str(sc_py.subcourse_id)])

        # POST with matching alive subcourse -> enrolls student into b_ongoing_mixed
        r_ok = bm_client.post(reverse('branch_students'), {
            'student_fullname': 'Alive Match Student',
            'student_username': 'alive_match_st',
            'student_email': 'alive_match@academy.edu',
            'student_password': 'Password@123',
            'enrolled_subcourse_ids': [str(sc_py.subcourse_id)],
            'batch_id': str(b_ongoing_mixed.batch_id),
        })
        self.assertEqual(r_ok.status_code, 302)
        st_ok = StudentProfile.objects.get(student_username='alive_match_st')
        self.assertTrue(BatchEnrollment.objects.filter(batch=b_ongoing_mixed, student=st_ok, status='active').exists())

        # POST selecting only sc_dj (already completed in b_ongoing_mixed) -> does NOT enroll
        r_skip = bm_client.post(reverse('branch_students'), {
            'student_fullname': 'Completed SC Student',
            'student_username': 'completed_sc_st',
            'student_email': 'completed_sc@academy.edu',
            'student_password': 'Password@123',
            'enrolled_subcourse_ids': [str(sc_dj.subcourse_id)],
            'batch_id': str(b_ongoing_mixed.batch_id),
        })
        self.assertEqual(r_skip.status_code, 302)
        st_skip = StudentProfile.objects.get(student_username='completed_sc_st')
        self.assertFalse(BatchEnrollment.objects.filter(batch=b_ongoing_mixed, student=st_skip).exists())

        # POST selecting completed batch -> does NOT enroll
        r_skip_comp = bm_client.post(reverse('branch_students'), {
            'student_fullname': 'Completed Batch Student',
            'student_username': 'completed_batch_st',
            'student_email': 'completed_batch@academy.edu',
            'student_password': 'Password@123',
            'enrolled_subcourse_ids': [str(sc_py.subcourse_id)],
            'batch_id': str(b_completed.batch_id),
        })
        self.assertEqual(r_skip_comp.status_code, 302)
        st_skip_comp = StudentProfile.objects.get(student_username='completed_batch_st')
        self.assertFalse(BatchEnrollment.objects.filter(batch=b_completed, student=st_skip_comp).exists())

    def test_student_profile_reuse_prevents_duplicates_in_admin_and_branch(self):
        sc_extra = SubCourse.objects.create(name='Reuse Check SC', created_by_admin=self.admin, is_active=True)
        initial_count = StudentProfile.objects.count()

        # Re-submitting an existing Branch A student in Branch Panel reuses the profile without duplicating
        bm_client = self._login_bm('bm_north')
        r_bm = bm_client.post(reverse('branch_students'), {
            'student_fullname': self.student_a1.student_fullname,
            'student_username': self.student_a1.student_username,
            'student_email': self.student_a1.student_email,
            'student_password': 'NewPassword@123',
            'enrolled_subcourse_ids': [str(sc_extra.subcourse_id)],
        })
        self.assertEqual(r_bm.status_code, 302)
        self.assertEqual(StudentProfile.objects.count(), initial_count)
        self.assertTrue(self.student_a1.enrolled_subcourses.filter(subcourse_id=sc_extra.subcourse_id).exists())

        # Re-submitting an existing student in Admin Panel reuses the existing profile without duplicating
        admin_client = self._login_admin()
        r_adm = admin_client.post(reverse('admin_panel_students'), {
            'student_fullname': self.student_a2.student_fullname,
            'student_username': self.student_a2.student_username,
            'student_email': self.student_a2.student_email,
            'student_password': 'NewPassword@123',
            'enrolled_subcourse_ids': [str(sc_extra.subcourse_id)],
        })
        self.assertEqual(r_adm.status_code, 302)
        self.assertEqual(StudentProfile.objects.count(), initial_count)
        self.assertTrue(self.student_a2.enrolled_subcourses.filter(subcourse_id=sc_extra.subcourse_id).exists())


















