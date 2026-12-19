from django.contrib import admin

from .models import (
    Branch,
    Employee,
    EmployeePerformanceReview,
    EmployeeTask,
    EmployeeWorkHistory,
    StudentBranchTransfer,
)


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    list_display = ('branch_name', 'branch_code', 'city', 'branch_manager', 'is_active', 'created_by_admin', 'created_at')
    list_filter = ('is_active', 'city')
    search_fields = ('branch_name', 'branch_code', 'city', 'email', 'phone')


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'username', 'email', 'designation', 'branch', 'join_date', 'is_active', 'created_by_admin')
    list_filter = ('designation', 'is_active', 'branch')
    search_fields = ('full_name', 'username', 'email', 'mobile')


@admin.register(StudentBranchTransfer)
class StudentBranchTransferAdmin(admin.ModelAdmin):
    list_display = ('student', 'from_branch', 'to_branch', 'transferred_by_admin', 'transferred_at')
    list_filter = ('from_branch', 'to_branch')
    search_fields = ('student__student_fullname', 'student__student_username', 'reason')


admin.site.register(EmployeeTask)
admin.site.register(EmployeePerformanceReview)
admin.site.register(EmployeeWorkHistory)
