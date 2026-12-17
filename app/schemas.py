from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class ExpenseBase(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(gt=0, decimal_places=2)
    category: str = Field(default="other", max_length=50)
    spent_on: date = Field(default_factory=date.today)


class ExpenseCreate(ExpenseBase):
    pass


class Expense(ExpenseBase):
    id: int
