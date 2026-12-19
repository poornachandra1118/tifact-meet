Models:
-------

Course_curriculum:
------------------
course_id
course_title
course_description
course_duration
course_thumbnail
syllabus
course_status


Batches:
--------
=>batch_id
=>trainer_name
=>Enroll_students
=>batch_title
=>batch_descriptions
=>total_strength
=>total classes completed
=>Average_attendence_rate
=>batch_timing
=>Total_batch_duration_in_sessions
=>room_name
=>batch_status :on_going|completed|started_soon

Assignments:
-----------
Assignment_id
Batch_id
Question
assignment_title
total_marks
due_date
allow_resubmission
max_attempts
attachment_file
is_published
created_by
posted_at


Assignment_submissions:
-----------------------
submission_id
Assignment_id
student_id
task_file
task_github_link
prev_all_files :text_formate
submission_text
submitted_at
attempt_number
marks_obtained
grade
graded_at
feedback
submitted_status : Pending / Submitted / Evaluated / Rejected

Attendence:
----------
attendance_id
live_class
student
join_date_time
leave_date_time
total_attended_minutes
attendance_percentage
attendance_status :Present / Absent / Late / Partial

Live_Class_details:
----------------
class_id
batch_id
session_title
session_description
meeting_id
meeting_link
meeting_password
scheduled_date
starting_time
ending_time
actual_start_time
actual_end_time
recording_url
created_by
status :Scheduled / Active / Completed / Cancelled

Student:

student_profile:
---------------
=>student_id
=>student_fullname
=>student_email
=>student_username
=>student_password
=>student_profile
=>reference
=>Enrolled Batches :multi selector
=>Course_certificates
=>student_resume


Trainer_profile:
---------------
trainer_id	
trainer_full_name	
trainer_skills	
trainer_additional_skills	
trainer_experience
trainer_mobile	
trainer_email	
trainer_user_name	
trainer_password	
trainer_profile	
trainer_bio
trainer_qualification
trainer_linkedin	
trainer_resume
total_trained_students
total_live_batches	
created_at
updated_at	
trainer_status




superadmin login:
-----------------
user_name :superadmin
passwored :1234

