"""Short transactions through libpq; credentials come from PostgreSQL environment variables."""
import os
import psycopg2
from psycopg2.extras import RealDictCursor


class Database:
    def __init__(self):
        self.connection = psycopg2.connect(os.environ.get('DATABASE_URL', ''), cursor_factory=RealDictCursor)
        self.execute('SET search_path TO clinic, public')
        self.execute("SET TIME ZONE 'Europe/Moscow'")
        self.execute("SET statement_timeout = '15s'")
        self.execute("SET lock_timeout = '5s'")

    def execute(self, query, params=None):
        cursor = self.connection.cursor()
        cursor.execute(query, params)
        return cursor

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        try:
            if kind is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.connection.close()


def connect():
    return Database()
