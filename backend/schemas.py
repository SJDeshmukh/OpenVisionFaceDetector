from pydantic import BaseModel, Field, root_validator, validator
from typing import Optional, List, Dict, Any
from datetime import datetime

MAX_ATTENDANCE_RANGE_DAYS = 31


def _validate_attendance_date_range(values):
    start_value = values.get('start_date')
    end_value = values.get('end_date')
    if not start_value or not end_value:
        return values

    start_date = datetime.strptime(start_value, '%Y-%m-%d').date()
    end_date = datetime.strptime(end_value, '%Y-%m-%d').date()
    if end_date < start_date:
        raise ValueError('end_date cannot be before start_date')
    if (end_date - start_date).days + 1 > MAX_ATTENDANCE_RANGE_DAYS:
        raise ValueError(
            f'attendance date range cannot exceed {MAX_ATTENDANCE_RANGE_DAYS} days'
        )
    return values

class AttendanceFilterSchema(BaseModel):
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    name: Optional[str] = None
    person_id: Optional[int] = None
    department: Optional[str] = None
    designation: Optional[str] = None
    shift: Optional[str] = None
    phone: Optional[str] = None
    person_type: Optional[str] = None
    limit: Optional[int] = 500
    offset: Optional[int] = 0

    @validator('start_date', 'end_date')
    def validate_attendance_date(cls, value):
        if value in (None, ''):
            return None
        normalized = str(value).strip()
        try:
            return datetime.strptime(normalized, '%Y-%m-%d').date().isoformat()
        except (TypeError, ValueError):
            raise ValueError('attendance dates must use YYYY-MM-DD')

    @root_validator(skip_on_failure=True)
    def validate_attendance_date_range(cls, values):
        return _validate_attendance_date_range(values)

    @validator('person_type')
    def validate_person_type(cls, value):
        if value is None:
            return value
        normalized = str(value).strip().lower()
        if normalized not in {'student', 'faculty', 'employee'}:
            raise ValueError('person_type must be student, faculty, or employee')
        return normalized

class PersonEventSchema(BaseModel):
    detected: bool = False
    recognized: bool = False
    name: Optional[str] = None
    person_id: Optional[Any] = None # Can be int or "local:UUID"
    confidence: Optional[float] = 0.0
    image: Optional[str] = None # Base64
    timestamp: Optional[str] = None
    is_attendance: bool = True
    device_id: Optional[str] = None
    device_name: Optional[str] = None
    vendor_id: Optional[int] = None
    business_type: Optional[str] = None
    source_event_id: Optional[str] = None
    source_timezone: Optional[str] = None
    event_source: Optional[str] = None
    status: Optional[str] = None
    mode_at_creation: Optional[str] = None


class ManualCheckoutSchema(BaseModel):
    person_id: int
    attendance_date: str
    checkout_time: str
    source_event_id: Optional[str] = None

    @validator('person_id')
    def validate_manual_checkout_person_id(cls, value):
        if int(value) <= 0:
            raise ValueError('person_id must be a positive integer')
        return int(value)

    @validator('attendance_date')
    def validate_manual_checkout_date(cls, value):
        try:
            return datetime.strptime(str(value).strip(), '%Y-%m-%d').date().isoformat()
        except (TypeError, ValueError):
            raise ValueError('attendance_date must use YYYY-MM-DD')

    @validator('checkout_time')
    def validate_manual_checkout_time(cls, value):
        normalized = str(value or '').strip()
        for time_format in ('%H:%M', '%H:%M:%S'):
            try:
                return datetime.strptime(normalized, time_format).strftime('%H:%M:%S')
            except (TypeError, ValueError):
                continue
        raise ValueError('checkout_time must use HH:MM or HH:MM:SS')

    @validator('source_event_id')
    def validate_manual_checkout_source_event_id(cls, value):
        if value is None:
            return None
        normalized = str(value).strip()
        if not normalized or len(normalized) > 128:
            raise ValueError('source_event_id must contain 1 to 128 characters')
        return normalized


class ManualCheckoutUpdateSchema(BaseModel):
    checkout_time: str

    @validator('checkout_time')
    def validate_manual_checkout_update_time(cls, value):
        normalized = str(value or '').strip()
        for time_format in ('%H:%M', '%H:%M:%S'):
            try:
                return datetime.strptime(normalized, time_format).strftime('%H:%M:%S')
            except (TypeError, ValueError):
                continue
        raise ValueError('checkout_time must use HH:MM or HH:MM:SS')


class ClassBatchStartSchema(BaseModel):
    class_id: Optional[int] = None
    exam_session_id: Optional[int] = None
    lecture_id: Optional[int] = None
    class_year: Optional[str] = ""
    division: Optional[str] = ""
    branch: Optional[str] = ""

class ClassBatchAddSchema(BaseModel):
    batch_id: str
    class_year: Optional[str] = ""
    division: Optional[str] = ""
    branch: Optional[str] = ""
    fast: Optional[bool] = True
    det_max_side: Optional[int] = None

class ClassBatchAssignment(BaseModel):
    item_id: str
    face_index: int
    person_id: Any
    # Old clients omit this field.  Defaulting to auto_match is deliberately
    # conservative: an unlabelled assignment may mark attendance, but it must
    # never be learned as a trusted gallery template.
    assignment_source: str = "auto_match"

    @validator('person_id')
    def validate_person_id(cls, value):
        try:
            normalized = int(value)
        except (TypeError, ValueError):
            raise ValueError('person_id must be a positive integer')
        if normalized <= 0:
            raise ValueError('person_id must be a positive integer')
        return normalized

    @validator('assignment_source')
    def validate_assignment_source(cls, value):
        normalized = str(value or '').strip().lower()
        allowed = {'auto_match', 'manual_confirm', 'manual_correction'}
        if normalized not in allowed:
            raise ValueError('assignment_source must be auto_match, manual_confirm, or manual_correction')
        return normalized

class ClassBatchCommitSchema(BaseModel):
    batch_id: str
    assignments: List[ClassBatchAssignment]
    class_year: Optional[str] = ""
    division: Optional[str] = ""
    branch: Optional[str] = ""
    threshold: Optional[float] = None

    @validator('threshold')
    def validate_threshold(cls, value):
        if value is None:
            return value
        normalized = float(value)
        if not 0.40 <= normalized <= 0.95:
            raise ValueError('threshold must be between 0.40 and 0.95')
        return normalized

class ClassBatchStatusSchema(BaseModel):
    batch_id: str

class ClassBatchFinalizeSchema(BaseModel):
    batch_id: str
    lecture_id: Optional[int] = None
    exam_session_id: Optional[int] = None

    @validator('exam_session_id', always=True)
    def validate_single_attendance_target(cls, value, values):
        lecture_id = values.get('lecture_id')
        if bool(lecture_id) == bool(value):
            raise ValueError('Select exactly one lecture or examination room')
        return value

class PayrollReportRequest(BaseModel):
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    person_type: Optional[str] = None

    @validator('start_date', 'end_date')
    def validate_report_date(cls, value):
        if value in (None, ''):
            return None
        normalized = str(value).strip()
        try:
            return datetime.strptime(normalized, '%Y-%m-%d').date().isoformat()
        except (TypeError, ValueError):
            raise ValueError('report dates must use YYYY-MM-DD')

    @root_validator(skip_on_failure=True)
    def validate_report_date_range(cls, values):
        return _validate_attendance_date_range(values)

    @validator('person_type')
    def validate_person_type(cls, value):
        if value is None:
            return value
        normalized = str(value).strip().lower()
        if normalized not in {'student', 'faculty', 'employee'}:
            raise ValueError('person_type must be student, faculty, or employee')
        return normalized

class PublicAttendanceRequest(BaseModel):
    student_number: str
    limit: Optional[int] = 50

class RegistrationBatchStartSchema(BaseModel):
    pass

class RegistrationBatchAddSchema(BaseModel):
    batch_id: str
    fast: Optional[bool] = False
    det_max_side: Optional[int] = None

class RegistrationBatchStatusSchema(BaseModel):
    batch_id: str

class RegistrationBatchAssignment(BaseModel):
    item_id: str
    face_index: int
    name: str
    phone: Optional[str] = ""
    student_number: Optional[str] = ""
    class_id: Optional[str] = ""
    class_year: Optional[str] = ""
    division: Optional[str] = ""
    branch: Optional[str] = ""
    person_type: Optional[str] = None
    custom_data: Optional[Dict[str, Any]] = {}

class RegistrationBatchCommitSchema(BaseModel):
    batch_id: str
    assignments: List[RegistrationBatchAssignment]
