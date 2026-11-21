from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
import psycopg2 as psycopg
from app.db import connect

app = FastAPI(title='МИС — амбулаторная клиника', version='1.0.0',
              description='Система сотрудников. Время передаётся с часовым поясом. Документация: /docs.')


def database():
    with connect() as db:
        yield db


@app.exception_handler(psycopg.Error)
def database_error(request, exc):
    code = exc.pgcode or ''
    messages = {'23505': 'Такая запись уже существует или платёж уже зарегистрирован',
                '23P01': 'Выбранное время уже занято', '23503': 'Объект связан с другими данными или ссылка неверна',
                '23502': 'Не заполнены обязательные данные', '42501': 'Недостаточно прав',
                'P0002': 'Объект не найден', '55P03': 'Ресурс занят. Повторите операцию',
                '40001': 'Конфликт транзакций. Повторите операцию', '40P01': 'Конфликт транзакций. Повторите операцию'}
    status = 403 if code == '42501' else 404 if code == 'P0002' else 409 if code in ('23505','23P01','55P03','40001','40P01') else 422 if code.startswith(('22','23')) else 503
    detail = exc.diag.message_primary if code == '23514' and not exc.diag.constraint_name else messages.get(code, 'Ошибка целостности данных' if status == 422 else 'База данных недоступна')
    return JSONResponse(status_code=status, content={'detail': detail, 'code': code})


@app.get('/health', tags=['Система'])
def health(db=Depends(database)):
    db.execute('SELECT 1')
    return {'status': 'ok'}
