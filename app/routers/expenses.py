from fastapi import APIRouter, HTTPException, status

from app.schemas import Expense, ExpenseCreate

router = APIRouter(prefix="/expenses", tags=["expenses"])

# In-memory storage; replace with a database later.
_expenses: dict[int, Expense] = {}
_next_id = 1


@router.get("", response_model=list[Expense])
def list_expenses() -> list[Expense]:
    return list(_expenses.values())


@router.post("", response_model=Expense, status_code=status.HTTP_201_CREATED)
def create_expense(payload: ExpenseCreate) -> Expense:
    global _next_id
    expense = Expense(id=_next_id, **payload.model_dump())
    _expenses[expense.id] = expense
    _next_id += 1
    return expense


@router.get("/{expense_id}", response_model=Expense)
def get_expense(expense_id: int) -> Expense:
    if expense_id not in _expenses:
        raise HTTPException(status_code=404, detail="Expense not found")
    return _expenses[expense_id]


@router.delete("/{expense_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_expense(expense_id: int) -> None:
    if _expenses.pop(expense_id, None) is None:
        raise HTTPException(status_code=404, detail="Expense not found")
