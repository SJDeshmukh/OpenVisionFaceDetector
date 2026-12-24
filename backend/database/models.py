from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import Column, Integer, String, Text, Float, DateTime, Date, ForeignKey, Boolean, LargeBinary, JSON, UniqueConstraint
from sqlalchemy.orm import relationship, declarative_base

db = SQLAlchemy()
Base = db.Model

class Vendor(Base):
    __tablename__ = 'vendors'
    id = Column(Integer, primary_key=True, autoincrement=True)
    company_name = Column(String(255), nullable=False)
    email = Column(String(255))
    phone = Column(String(50))
    address = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    status = Column(String(50), default='active')
    registration_config = Column(Text)
    contact_person = Column(String(255))
    web_login_enabled = Column(Integer, default=1)
    web_auth_mode = Column(String(32), default='both')
    frontend_bundle_id = Column(String(255))
    backend_service_id = Column(String(255))
    vertical = Column(String(255))
    attendance_type = Column(String(50), default='total_time')
    retention_days = Column(Integer, default=90)
    num_rectors = Column(Integer, default=0)
    num_hods = Column(Integer, default=0)
    departments = Column(Text)
    kiosk_pin = Column(String(50), default='8888')
    kiosk_username = Column(String(255))
    threshold = Column(Float, default=0.60)
    cooldown = Column(Integer, default=30)
    max_faces_per_frame = Column(Integer, default=5)

    # Relationships
    companies = relationship("Company", back_populates="vendor")
    faces = relationship("Face", back_populates="vendor")
    attendance = relationship("Attendance", back_populates="vendor")
    system_users = relationship("SystemUser", back_populates="vendor")
    subscription = relationship("Subscription", back_populates="vendor", uselist=False)
    devices = relationship("VendorDevice", back_populates="vendor")
    parent_users = relationship("ParentUser", back_populates="vendor")
    leave_requests = relationship("LeaveRequest", back_populates="vendor")
    leave_staff = relationship("LeaveStaff", back_populates="vendor")
    whatsapp_setting = relationship("VendorWhatsAppSetting", back_populates="vendor", uselist=False)

class Company(Base):
    __tablename__ = 'companies'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    name = Column(String(255))
    working_hours = Column(Float)
    shifts = Column(Text) # JSON string
    draft_timetable = Column(Text) # JSON string
    live_timetable = Column(Text) # JSON string
    last_modified_by = Column(String(255))
    last_modified_at = Column(DateTime)
    published_by = Column(String(255))
    published_at = Column(DateTime)

    vendor = relationship("Vendor", back_populates="companies")

class Face(Base):
    __tablename__ = 'faces'
    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255))
    templates = Column(Text) # Base64 encoded or JSON
    face_image = Column(Text) # Base64 or Path
    department = Column(String(255))
    designation = Column(String(255))
    phone = Column(String(50))
    shift = Column(String(50))
    daily_wage = Column(Float, default=0.0)
    late_allowance_days = Column(Integer)
    late_deduction_amount = Column(Float)
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    custom_data = Column(Text) # JSON string
    display_id = Column(Integer)
    student_status = Column(String(50), default='active')
    hostel_status = Column(String(50), default='not_applicable')
    login_enabled = Column(Integer, default=1)
    exit_date = Column(Date)
    exit_reason = Column(Text)
    status_updated_at = Column(DateTime)
    status_updated_by = Column(String(255))

    vendor = relationship("Vendor", back_populates="faces")
    attendance_records = relationship("Attendance", back_populates="person")
    system_user = relationship("SystemUser", back_populates="person", uselist=False)
    embeddings = relationship("PersonEmbedding", back_populates="person")
    leave_requests = relationship("LeaveRequest", back_populates="student")

class Attendance(Base):
    __tablename__ = 'attendance'
    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255))
    timestamp = Column(DateTime, default=datetime.utcnow)
    status = Column(String(50))
    captured_image = Column(Text) # Base64 or Path
    activity = Column(String(255))
    is_late = Column(Integer, default=0)
    device_id = Column(String(255))
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    person_id = Column(Integer, ForeignKey('faces.id'))

    vendor = relationship("Vendor", back_populates="attendance")
    person = relationship("Face", back_populates="attendance_records")

class AttendanceEvent(Base):
    """Immutable capture ledger; calculated attendance must not overwrite it."""
    __tablename__ = 'attendance_events'
    __table_args__ = (
        UniqueConstraint('vendor_id', 'source', 'source_event_id', name='uq_attendance_event_source'),
    )
    id = Column(String(36), primary_key=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    person_id = Column(Integer, ForeignKey('faces.id'), nullable=False)
    legacy_attendance_id = Column(Integer, ForeignKey('attendance.id'))
    event_type = Column(String(30), nullable=False)
    event_time_utc = Column(DateTime, nullable=False)
    event_timezone = Column(String(64), nullable=False)
    received_at_utc = Column(DateTime, nullable=False, default=datetime.utcnow)
    source = Column(String(40), nullable=False)
    source_event_id = Column(String(255), nullable=False)
    device_id = Column(String(255))
    location_id = Column(Integer)
    activity_code = Column(String(255))
    verification_method = Column(String(40))
    verification_score = Column(Float)
    captured_image_reference = Column(Text)
    payload_metadata = Column(Text)
    ingestion_status = Column(String(30), nullable=False, default='ACCEPTED')
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class Location(Base):
    __tablename__ = 'locations'
    __table_args__ = (UniqueConstraint('vendor_id', 'code', name='uq_location_vendor_code'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    code = Column(String(80), nullable=False)
    name = Column(String(255), nullable=False)
    location_type = Column(String(40), nullable=False, default='OFFICE')
    timezone = Column(String(64), nullable=False, default='Asia/Kolkata')
    address = Column(Text)
    geofence_lat = Column(Float)
    geofence_lng = Column(Float)
    geofence_radius_m = Column(Float)
    is_active = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class OrganizationUnit(Base):
    __tablename__ = 'organization_units'
    __table_args__ = (UniqueConstraint('vendor_id', 'code', name='uq_org_unit_vendor_code'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    parent_id = Column(Integer, ForeignKey('organization_units.id'))
    location_id = Column(Integer, ForeignKey('locations.id'))
    code = Column(String(80), nullable=False)
    name = Column(String(255), nullable=False)
    unit_type = Column(String(40), nullable=False)
    is_active = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class PersonOrganizationAssignment(Base):
    __tablename__ = 'person_organization_assignments'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    person_id = Column(Integer, ForeignKey('faces.id'), nullable=False)
    organization_unit_id = Column(Integer, ForeignKey('organization_units.id'), nullable=False)
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)
    is_primary = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class Shift(Base):
    __tablename__ = 'shifts'
    __table_args__ = (UniqueConstraint('vendor_id', 'code', name='uq_shift_vendor_code'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    code = Column(String(80), nullable=False)
    name = Column(String(255), nullable=False)
    is_active = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class ShiftVersion(Base):
    __tablename__ = 'shift_versions'
    __table_args__ = (UniqueConstraint('shift_id', 'version_number', name='uq_shift_version_number'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    shift_id = Column(Integer, ForeignKey('shifts.id'), nullable=False)
    version_number = Column(Integer, nullable=False)
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)
    start_time = Column(String(5), nullable=False)
    end_time = Column(String(5), nullable=False)
    timezone = Column(String(64), nullable=False, default='Asia/Kolkata')
    operational_day_offset = Column(Integer, nullable=False, default=0)
    grace_minutes = Column(Integer, nullable=False, default=0)
    is_cross_midnight = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class ShiftSegment(Base):
    __tablename__ = 'shift_segments'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    shift_version_id = Column(Integer, ForeignKey('shift_versions.id'), nullable=False)
    segment_type = Column(String(30), nullable=False)
    start_time = Column(String(5), nullable=False)
    end_time = Column(String(5), nullable=False)
    is_paid = Column(Integer, nullable=False, default=1)
    sequence = Column(Integer, nullable=False, default=0)

class ShiftAssignment(Base):
    __tablename__ = 'shift_assignments'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    shift_id = Column(Integer, ForeignKey('shifts.id'), nullable=False)
    scope_type = Column(String(30), nullable=False)
    person_id = Column(Integer, ForeignKey('faces.id'))
    organization_unit_id = Column(Integer, ForeignKey('organization_units.id'))
    location_id = Column(Integer, ForeignKey('locations.id'))
    group_key = Column(String(255))
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)
    priority = Column(Integer, nullable=False, default=0)
    assignment_source = Column(String(40), nullable=False, default='MANUAL')
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class HolidayCalendar(Base):
    __tablename__ = 'holiday_calendars'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    location_id = Column(Integer, ForeignKey('locations.id'))
    name = Column(String(255), nullable=False)
    timezone = Column(String(64), nullable=False, default='Asia/Kolkata')
    is_active = Column(Integer, nullable=False, default=1)

class Holiday(Base):
    __tablename__ = 'holidays'
    __table_args__ = (UniqueConstraint('calendar_id', 'holiday_date', name='uq_calendar_holiday_date'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    calendar_id = Column(Integer, ForeignKey('holiday_calendars.id'), nullable=False)
    holiday_date = Column(Date, nullable=False)
    name = Column(String(255), nullable=False)
    is_paid = Column(Integer, nullable=False, default=1)

class WeeklyOffPattern(Base):
    __tablename__ = 'weekly_off_patterns'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    name = Column(String(255), nullable=False)
    weekdays = Column(Text, nullable=False, default='[]')
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)
    location_id = Column(Integer, ForeignKey('locations.id'))
    organization_unit_id = Column(Integer, ForeignKey('organization_units.id'))

class SystemUser(Base):
    __tablename__ = 'system_users'
    username = Column(String(255), primary_key=True)
    password = Column(String(255))
    password_plain = Column(String(255))
    role = Column(String(50))
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    person_id = Column(Integer, ForeignKey('faces.id'))
    has_set_password = Column(Integer, default=0)
    force_password_change = Column(Integer, default=0)
    last_active_at = Column(DateTime)
    kiosk_pin = Column(String(50), default='8888')
    is_kiosk = Column(Integer, default=0)

    vendor = relationship("Vendor", back_populates="system_users")
    person = relationship("Face", back_populates="system_user")


class ExternalAuthIdentity(Base):
    __tablename__ = 'external_auth_identities'
    __table_args__ = (
        UniqueConstraint('provider', 'provider_subject'),
        UniqueConstraint('provider', 'username'),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    provider = Column(String(50), nullable=False)
    provider_subject = Column(String(255), nullable=False)
    username = Column(String(255), ForeignKey('system_users.username', ondelete='CASCADE', onupdate='CASCADE'), nullable=False)
    vendor_id = Column(Integer, ForeignKey('vendors.id', ondelete='CASCADE'))
    email = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, default=datetime.utcnow)

class Subscription(Base):
    __tablename__ = 'subscriptions'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), unique=True)
    plan_type = Column(String(50))
    start_date = Column(DateTime)
    end_date = Column(DateTime)
    status = Column(String(50), default='active')
    max_users = Column(Integer)
    max_employees = Column(Integer)
    max_staff_users = Column(Integer)
    max_active_students = Column(Integer)
    max_face_profiles = Column(Integer)
    cost_per_user = Column(Float)
    setup_fee = Column(Float)
    setup_fee_paid = Column(Integer)
    features = Column(Text) # JSON string
    max_mobile_devices = Column(Integer, default=1)
    cost_per_employee = Column(Float, default=0.0)
    grace_period_days = Column(Integer, default=0)
    max_web_sessions = Column(Integer, default=1)

    vendor = relationship("Vendor", back_populates="subscription")

class AutomatedReportSchedule(Base):
    __tablename__ = 'automated_report_schedules'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), unique=True, nullable=False)
    enabled = Column(Integer, default=0)
    recipient_email = Column(String(255))
    timezone = Column(String(64), default='Asia/Kolkata')
    send_time = Column(String(5), default='08:00')
    operational_day_cutoff = Column(String(5), default='07:00')
    grace_minutes = Column(Integer, default=30)
    frequencies = Column(Text, default='[]')
    daily_days = Column(Text, default='[]')
    weekly_days = Column(Text, default='[]')
    monthly_mode = Column(String(32), default='last_working_day')
    monthly_day = Column(Integer)
    report_types = Column(Text, default='["attendance_detail", "attendance_summary"]')
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

class AutomatedReportDelivery(Base):
    __tablename__ = 'automated_report_deliveries'
    __table_args__ = (UniqueConstraint('schedule_id', 'frequency', 'period_start', 'period_end', name='uq_automated_report_delivery_period'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    schedule_id = Column(Integer, ForeignKey('automated_report_schedules.id'), nullable=False)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    frequency = Column(String(32), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    status = Column(String(20), default='queued')
    attempts = Column(Integer, default=0)
    recipient_email = Column(String(255))
    message_id = Column(String(255))
    error = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    sent_at = Column(DateTime)

class ReportDeliveryJob(Base):
    __tablename__ = 'report_delivery_jobs'
    id = Column(String(64), primary_key=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    report_kind = Column(String(40), nullable=False)
    reference_id = Column(String(64))
    person_id = Column(Integer)
    idempotency_key = Column(String(255), unique=True, nullable=False)
    recipient_email = Column(String(255), nullable=False)
    artifact_key = Column(Text)
    status = Column(String(20), default='queued', nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    message_id = Column(String(500))
    error = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    prepared_at = Column(DateTime)
    sent_at = Column(DateTime)

class XChatConversation(Base):
    __tablename__ = 'xchat_conversations'
    id = Column(String(36), primary_key=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    username = Column(String(255), nullable=False)
    title = Column(String(160))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

class XChatMessage(Base):
    __tablename__ = 'xchat_messages'
    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(36), ForeignKey('xchat_conversations.id'), nullable=False)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    username = Column(String(255), nullable=False)
    role = Column(String(16), nullable=False)
    content = Column(Text, nullable=False)
    tool_name = Column(String(80))
    message_metadata = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

class VendorDevice(Base):
    __tablename__ = 'vendor_devices'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    device_id = Column(String(255))
    device_name = Column(String(255))
    registered_at = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime)
    last_active_at = Column(DateTime)
    battery_level = Column(Float)

    vendor = relationship("Vendor", back_populates="devices")

class AppUpdateDeviceStatus(Base):
    __tablename__ = 'app_update_device_status'
    __table_args__ = (
        UniqueConstraint('vendor_id', 'device_id', 'target_version_code', name='uq_device_update_target'),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    device_id = Column(String(255), nullable=False)
    release_id = Column(Integer)
    target_version_code = Column(Integer, nullable=False)
    installed_version_code = Column(Integer)
    installed_version_name = Column(String(64))
    status = Column(String(32), nullable=False)
    progress = Column(Integer)
    error_code = Column(String(64))
    error_message = Column(Text)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class ActiveSession(Base):
    __tablename__ = 'active_sessions'
    token = Column(String(255), primary_key=True)
    username = Column(String(255))
    vendor_id = Column(Integer)
    device_id = Column(String(255))
    platform = Column(String(50))
    last_active = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)

class Invoice(Base):
    __tablename__ = 'invoices'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    amount = Column(Float)
    status = Column(String(50), default='generated')
    due_date = Column(Date)
    generated_at = Column(DateTime, default=datetime.utcnow)
    paid_at = Column(DateTime)
    invoice_date = Column(Date)
    details = Column(Text)

class InvoiceProfile(Base):
    __tablename__ = 'invoice_profiles'
    vendor_id = Column(Integer, ForeignKey('vendors.id', ondelete='CASCADE'), primary_key=True)
    template_json = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class InvoicePeriod(Base):
    __tablename__ = 'invoice_periods'
    __table_args__ = (
        UniqueConstraint('vendor_id', 'name', 'start_date', 'end_date', name='uq_invoice_period_vendor_range'),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id', ondelete='CASCADE'), nullable=False)
    name = Column(String(100), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

class InvoiceSequence(Base):
    __tablename__ = 'invoice_sequences'
    financial_year = Column(String(20), primary_key=True)
    last_value = Column(Integer, nullable=False, default=0)

class AuditLog(Base):
    __tablename__ = 'audit_logs'
    id = Column(Integer, primary_key=True, autoincrement=True)
    actor_username = Column(String(255))
    actor_role = Column(String(50))
    target_vendor_id = Column(Integer)
    action = Column(String(255))
    details = Column(Text)
    ip = Column(String(50))
    timestamp = Column(DateTime, default=datetime.utcnow)

class SystemSetting(Base):
    __tablename__ = 'system_settings'
    key = Column(String(255), primary_key=True)
    value = Column(Text)

class ParentUser(Base):
    __tablename__ = 'parent_users'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    username = Column(String(255), unique=True)
    password = Column(String(255))
    contact_email = Column(String(255))
    contact_phone = Column(String(50))
    student_number = Column(String(255))
    selected_person_id = Column(Integer)
    preferred_language = Column(String(10), nullable=False, default='en')
    device_id = Column(String(255))
    fcm_token = Column(String(255))
    session_version = Column(Integer, default=1)
    face_image = Column(Text)
    face_template = Column(Text)
    face_server_template = Column(Text)
    face_server_model_version = Column(String(100))
    created_at = Column(DateTime, default=datetime.utcnow)

    vendor = relationship("Vendor", back_populates="parent_users")


class ParentFaceChallenge(Base):
    __tablename__ = 'parent_face_challenges'
    challenge_hash = Column(String(64), primary_key=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey('parent_users.id'), nullable=False, index=True)
    purpose = Column(String(32), nullable=False)
    leave_request_id = Column(Integer)
    action = Column(String(32), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)


class ParentFaceRegistrationRequest(Base):
    __tablename__ = 'parent_face_registration_requests'
    request_hash = Column(String(64), primary_key=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey('parent_users.id'), nullable=False, index=True)
    challenge_hash = Column(String(64), nullable=False)
    status = Column(String(32), nullable=False, default='pending')
    response_json = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ParentSecurityEvent(Base):
    __tablename__ = 'parent_security_events'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey('parent_users.id'), nullable=False, index=True)
    leave_request_id = Column(Integer)
    event_type = Column(String(40), nullable=False)
    session_version = Column(Integer, nullable=False)
    client_ip = Column(String(64))
    user_agent = Column(String(255))
    similarity = Column(Float)
    details = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

class LeaveRequest(Base):
    __tablename__ = 'leave_requests'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    student_id = Column(Integer, ForeignKey('faces.id'))
    leave_type = Column(String(50))
    reason = Column(Text)
    start_date = Column(Date)
    end_date = Column(Date)
    start_time = Column(String(50))
    end_time = Column(String(50))
    parent_status = Column(String(50), default='pending')
    rector_status = Column(String(50), default='pending')
    hod_status = Column(String(50), default='pending')
    final_status = Column(String(50), default='pending')
    created_at = Column(DateTime, default=datetime.utcnow)

    vendor = relationship("Vendor", back_populates="leave_requests")
    student = relationship("Face", back_populates="leave_requests")

class StudentParent(Base):
    __tablename__ = 'student_parents'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer)
    person_id = Column(Integer)
    parent_id = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)

class ParentToken(Base):
    __tablename__ = 'parent_tokens'
    token = Column(String(255), primary_key=True)
    vendor_id = Column(Integer)
    student_number = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)

class PersonEmbedding(Base):
    __tablename__ = 'person_embeddings'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer)
    person_id = Column(Integer, ForeignKey('faces.id'))
    class_year = Column(String(50))
    division = Column(String(50))
    branch = Column(String(255))
    vec = Column(LargeBinary)
    dim = Column(Integer)
    struct_vec = Column(LargeBinary)
    landmarks_3d = Column(Text)
    model_version = Column(String(100), default='adaface-ir101-webface12m-v1')
    quality_score = Column(Float)
    source = Column(String(50), default='registration')
    status = Column(String(30), default='trusted')
    confirmed_by = Column(String(255))
    confirmed_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)

    person = relationship("Face", back_populates="embeddings")

class ClassBatch(Base):
    __tablename__ = 'class_batches'
    id = Column(String(255), primary_key=True)
    vendor_id = Column(Integer)
    class_id = Column(Integer)
    exam_session_id = Column(Integer)
    lecture_id = Column(Integer)
    class_year = Column(String(50))
    division = Column(String(50))
    branch = Column(String(255))
    status = Column(String(50), default='active')
    submitted_by = Column(String(255))
    submitted_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)

class ClassBatchItem(Base):
    __tablename__ = 'class_batch_items'
    id = Column(String(255), primary_key=True)
    batch_id = Column(String(255))
    seq = Column(Integer)
    image_b64 = Column(Text)
    annotated_b64 = Column(Text)
    faces_json = Column(Text)
    status = Column(String(50))
    created_at = Column(DateTime, default=datetime.utcnow)

class LeaveStaff(Base):
    __tablename__ = 'leave_staff'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'))
    name = Column(String(255))
    role = Column(String(50))
    pin = Column(String(50))
    department = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)

    vendor = relationship("Vendor", back_populates="leave_staff")


class LeaveWorkflow(Base):
    __tablename__ = 'leave_workflows'
    __table_args__ = (UniqueConstraint('vendor_id', 'version'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    name = Column(String(120), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    is_active = Column(Integer, nullable=False, default=1)
    created_by = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)


class LeaveWorkflowStage(Base):
    __tablename__ = 'leave_workflow_stages'
    __table_args__ = (
        UniqueConstraint('workflow_id', 'sequence'),
        UniqueConstraint('workflow_id', 'stage_key'),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    workflow_id = Column(Integer, ForeignKey('leave_workflows.id', ondelete='CASCADE'), nullable=False)
    stage_key = Column(String(100), nullable=False)
    display_name = Column(String(80), nullable=False)
    actor_type = Column(String(30), nullable=False)
    role_key = Column(String(100))
    sequence = Column(Integer, nullable=False)
    department_scoped = Column(Integer, nullable=False, default=0)
    auth_method = Column(String(30), nullable=False, default='staff_session')


class LeaveRequestStage(Base):
    __tablename__ = 'leave_request_stages'
    __table_args__ = (UniqueConstraint('request_id', 'sequence'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    request_id = Column(Integer, ForeignKey('leave_requests.id', ondelete='CASCADE'), nullable=False)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    workflow_id = Column(Integer, ForeignKey('leave_workflows.id'))
    workflow_version = Column(Integer, nullable=False)
    stage_key = Column(String(100), nullable=False)
    display_name = Column(String(80), nullable=False)
    actor_type = Column(String(30), nullable=False)
    role_key = Column(String(100))
    sequence = Column(Integer, nullable=False)
    department_scoped = Column(Integer, nullable=False, default=0)
    auth_method = Column(String(30), nullable=False)
    status = Column(String(30), nullable=False, default='pending')
    actor_id = Column(String(100))
    actor_name = Column(String(255))
    decided_at = Column(DateTime)
    decision_metadata = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

class VendorWhatsAppSetting(Base):
    __tablename__ = 'vendor_whatsapp_settings'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), unique=True, nullable=False)
    instance_name = Column(String(100))
    phone_number = Column(String(50))
    status = Column(String(50), default='disconnected')
    auto_punch_alerts = Column(Integer, default=1)
    auto_leave_alerts = Column(Integer, default=1)
    auto_advance_alerts = Column(Integer, default=1)
    auto_late_alerts = Column(Integer, default=0)
    lecture_parent_alerts = Column(Integer, default=0)
    lecture_parent_statuses = Column(Text, default='["present", "absent"]')
    lecture_parent_template = Column(Text)
    last_connected_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    vendor = relationship("Vendor", back_populates="whatsapp_setting")


class LectureWhatsAppDelivery(Base):
    __tablename__ = 'lecture_whatsapp_deliveries'
    __table_args__ = (
        UniqueConstraint(
            'vendor_id', 'lecture_id', 'person_id', 'attendance_status',
            name='uq_lecture_whatsapp_delivery_status',
        ),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    lecture_id = Column(Integer, ForeignKey('lectures.id'), nullable=False)
    person_id = Column(Integer, ForeignKey('faces.id'), nullable=False)
    attendance_status = Column(String(20), nullable=False)
    recipient_phone = Column(String(50))
    status = Column(String(30), nullable=False, default='queued')
    attempts = Column(Integer, nullable=False, default=0)
    error = Column(Text)
    message_id = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)
    attempted_at = Column(DateTime)
    sent_at = Column(DateTime)

class VendorDeviceToken(Base):
    __tablename__ = 'vendor_device_tokens'
    id = Column(Integer, primary_key=True, autoincrement=True)
    vendor_id = Column(Integer, ForeignKey('vendors.id'), nullable=False)
    device_id = Column(String(255))
    fcm_token = Column(String(255), nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

