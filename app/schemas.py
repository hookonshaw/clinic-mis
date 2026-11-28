from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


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
