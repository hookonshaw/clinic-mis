from fastapi import FastAPI

app = FastAPI(title='МИС — амбулаторная клиника', version='1.0.0',
              description='Система сотрудников. Время передаётся с часовым поясом. Документация: /docs.')
