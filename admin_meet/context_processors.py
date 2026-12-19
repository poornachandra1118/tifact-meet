"""
Context processor that exposes per-institute white-label branding
(Institute Name & Institute Logo) to Admin, Trainer, and Student templates.
"""

from admin_meet.models import AdminProfile


def institute_branding(request):
    brand_admin = None
    path = getattr(request, 'path', '') or ''

    if path.startswith('/admin-panel/'):
        brand_admin = getattr(request, 'admin_profile', None)
        if brand_admin is None:
            admin_id = request.session.get('admin_id')
            if admin_id:
                brand_admin = AdminProfile.objects.filter(admin_id=admin_id).first()
    elif path.startswith('/trainer/'):
        trainer = getattr(request, 'trainer', None)
        if trainer is not None:
            brand_admin = getattr(trainer, 'created_by_admin', None)
    elif path.startswith('/student/'):
        student = getattr(request, 'student', None)
        if student is not None:
            brand_admin = getattr(student, 'created_by_admin', None)
    elif path.startswith('/branch/'):
        brand_admin = getattr(request, 'branch_admin', None)
        if brand_admin is None:
            manager = getattr(request, 'branch_manager', None)
            if manager is not None:
                brand_admin = getattr(manager, 'created_by_admin', None)

    logo_url = ''
    if brand_admin and brand_admin.institute_logo:
        try:
            logo_url = brand_admin.institute_logo.url
        except ValueError:
            logo_url = ''

    return {
        'institute_brand': {
            'name': brand_admin.display_institute_name if brand_admin else '',
            'logo_url': logo_url,
            'has_custom_name': bool(brand_admin and (brand_admin.institute_name or '').strip()),
            'admin': brand_admin,
        }
    }
