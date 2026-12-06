"""Create a local ignored .env file with random credentials; never overwrite it."""
from pathlib import Path
import secrets


def configure():
    path=Path('.env')
    values={'POSTGRES_DB':'clinic','POSTGRES_USER':'clinic_owner','POSTGRES_PASSWORD':secrets.token_urlsafe(24),
            'APP_DB_PASSWORD':secrets.token_urlsafe(24),'ADMIN_LOGIN':'admin',
            'ADMIN_PASSWORD':secrets.token_urlsafe(18),'DEMO_PASSWORD':secrets.token_urlsafe(18)}
    with path.open('x',encoding='utf-8') as stream:
        stream.write('\n'.join(f'{key}={value}' for key,value in values.items())+'\n')
    path.chmod(0o600)
    print('Created .env. Administrator and demo credentials are stored there.')


if __name__=='__main__': configure()
