from django.contrib import admin

from .models import *


@admin.register(SubCourse)
class SubCourseAdmin(admin.ModelAdmin):
    list_display = ('name', 'course', 'is_active', 'created_by_admin', 'created_at')
    search_fields = ('name', 'description')
    list_filter = ('is_active', 'created_by_admin')


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ('name', 'course', 'subcourse', 'is_active', 'created_by_admin', 'created_at')
    search_fields = ('name', 'description')
    list_filter = ('is_active', 'course', 'subcourse')


@admin.register(Topic)
class TopicAdmin(admin.ModelAdmin):
    list_display = ('title', 'subcourse', 'subject', 'order', 'created_at')
    list_filter = ('subcourse', 'subject')
    search_fields = ('title', 'subcourse__name', 'subject__name')


@admin.register(MCQQuestion)
class QuestionBankAdmin(admin.ModelAdmin):
    list_display = ('order', 'subcourse', 'topic', 'short_question', 'correct_option', 'is_active')
    list_filter = ('subcourse', 'topic', 'correct_option', 'is_active')
    search_fields = ('question_text', 'option_a', 'option_b', 'option_c', 'option_d', 'topic__title', 'subcourse__name')

    def short_question(self, obj):
        return obj.question_text[:80]
    short_question.short_description = 'Question'


@admin.register(ActivatedTopicQuestion)
class ActivatedTopicQuestionAdmin(admin.ModelAdmin):
    list_display = ('activated_topic', 'sequence_order', 'question')
    list_filter = ('activated_topic__batch', 'activated_topic__topic')


class SubscriptionPlanDetailsInline(admin.StackedInline):
    model = SubscriptionPlanDetails
    extra = 0
    max_num = 1


@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'display_order', 'is_free_trial', 'is_active', 'updated_at')
    list_display_links = ('name',)
    list_editable = ('display_order', 'is_active')
    list_filter = ('is_free_trial', 'is_active')
    search_fields = ('name', 'code')
    inlines = [SubscriptionPlanDetailsInline]


@admin.register(SubscriptionPlanDetails)
class SubscriptionPlanDetailsAdmin(admin.ModelAdmin):
    list_display = ('plan', 'title', 'badge_text', 'price', 'duration_days', 'accent_theme', 'is_popular', 'updated_at')
    list_filter = ('accent_theme', 'is_popular', 'plan__is_free_trial', 'plan__is_active')
    search_fields = ('plan__name', 'plan__code', 'title', 'badge_text')


admin.site.register(CourseCurriculum)
admin.site.register(Batch)
admin.site.register(BatchEnrollment)
admin.site.register(Assignment)
admin.site.register(AssignmentSubmission)
admin.site.register(Attendance)
admin.site.register(LiveClass)
admin.site.register(SubscriptionRequest)
admin.site.register(SubscriptionReactivationRequest)
admin.site.register(SuperAdminProfile)
admin.site.register(AdminProfile)
admin.site.register(BatchSubCourse)
admin.site.register(ActivatedTopic)
admin.site.register(StudentTopicAttempt)
admin.site.register(StudentAnswer)
admin.site.register(InstituteAnnouncement)
admin.site.register(AIChatSession)
admin.site.register(AIChatMessage)
