"""
Management command: python manage.py seed_question_bank

Seeds all built-in Subcourses, Topics, and 50 genuine technical MCQs per Topic
(21 topics x 50 = 1,050 dynamic Question Bank records) into the database, and
backfills MCQQuestion.subcourse on any existing rows.
"""

from django.core.management.base import BaseCommand

from admin_meet.exam_utils import ensure_default_exam_catalog
from admin_meet.models import MCQQuestion, SubCourse, Topic


class Command(BaseCommand):
    help = 'Seed dynamic Subcourses, Topics, and 50 technical MCQ questions per Topic into the Question Bank.'

    def handle(self, *args, **options):
        result = ensure_default_exam_catalog(force=True)
        total_sc = SubCourse.objects.count()
        total_t = Topic.objects.count()
        total_q = MCQQuestion.objects.count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Question Bank seeded successfully! "
                f"Newly created -> Subcourses: {result['created_subcourses']}, "
                f"Topics: {result['created_topics']}, Questions: {result['created_questions']}. "
                f"Database totals -> {total_sc} Subcourses, {total_t} Topics, {total_q} Questions."
            )
        )
