from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Timed(Model):
    @model_validator(mode='after')
    def timezone_required(self):
        for name in ('starts_at', 'ends_at'):
            value = getattr(self, name, None)
            if value is not None and value.utcoffset() is None:
                raise ValueError(f'{name}: укажите часовой пояс, например +03:00')
        return self


class Login(Model):
    login: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024)


class Patient(Model):
    full_name: str = Field(min_length=1, max_length=255)
    date_of_birth: date
    phone: str = Field(min_length=1, max_length=30)
    passport: str | None = Field(default=None, min_length=1, max_length=30)
    email: str | None = Field(default=None, max_length=255)


class User(Model):
    login: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=10, max_length=1024)
    full_name: str = Field(min_length=1, max_length=255)
    role: Literal['admin', 'registrar', 'doctor']
    is_active: bool = True


class Doctor(Model):
    user_id: int = Field(gt=0)
    specialty_id: int = Field(gt=0)


class Specialty(Model):
    name: str = Field(min_length=1, max_length=150)
    description: str | None = None


class Office(Model):
    number: str = Field(min_length=1, max_length=20)
    floor: int = Field(ge=-32768, le=32767)
    description: str | None = None


class Service(Model):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=255)
    current_price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    description: str | None = None
    is_active: bool = True


class Disease(Model):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None


class Schedule(Timed):
    doctor_id: int = Field(gt=0)
    office_id: int = Field(gt=0)
    starts_at: datetime
    ends_at: datetime


class SchedulePatch(Timed):
    doctor_id: int | None = Field(default=None, gt=0)
    office_id: int | None = Field(default=None, gt=0)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    is_open: bool | None = None


class Booking(Timed):
    schedule_id: int = Field(gt=0)
    patient_id: int = Field(gt=0)
    starts_at: datetime
    reason_for_visit: str | None = Field(default=None, max_length=2000)


class Reason(Model):
    reason: str = Field(min_length=1, max_length=2000)


class Move(Reason, Timed):
    schedule_id: int = Field(gt=0)
    starts_at: datetime


class Record(Model):
    complaints: str | None = None
    examination: str | None = None
    conclusion: str | None = None
    recommendations: str | None = None


class Diagnosis(Model):
    disease_id: int = Field(gt=0)
    is_primary: bool = False
    description: str | None = None


class VisitService(Model):
    service_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


class Payment(Model):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    method: Literal['cash', 'card']
