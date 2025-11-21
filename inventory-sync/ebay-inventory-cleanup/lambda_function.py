import json
import logging
import psycopg2
from boto3.session import Session
from botocore.exceptions import ClientError
from os import environ

logger = logging.getLogger()
logger.setLevel(logging.INFO)


session = Session()
secrets_manager = session.client(service_name='secretsmanager', region_name=environ.get('APP_REGION'))

class APISecrets:
    def __init__(self):
        self.get_secrets()
    def get_secrets(self):
        try:
            get_secret_value_response = secrets_manager.get_secret_value(
                SecretId=environ.get('SECRETS')
            )
        except ClientError as e:
            raise e
        secrets = json.loads(get_secret_value_response['SecretString'])
        for key, value in secrets.items():
            setattr(self, key, value)

secrets = APISecrets()


def get_db_conn():
    return psycopg2.connect(
        host=secrets.DB_HOST,
        dbname=secrets.DB_NAME,
        user=secrets.DB_USER,
        password=secrets.DB_PASSWORD,
        connect_timeout=3,
    )


def lambda_handler(event, context):

    user_id = event["user_id"]
    sync_id = event["sync_id"]

    logger.info(f"Deactivating stale ebay_ingestion rows for user_id={user_id}, sync_id={sync_id}")

    sql = f"""
    UPDATE {secrets.EBAY_INGEST_TABLE}
    SET active = FALSE,
        updated_at = now()
    WHERE user_id = %s
      AND active = TRUE
      AND (sync_id IS NULL OR sync_id <> %s);
    """

    conn = get_db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(sql, (user_id, sync_id))
                logger.info(f"Deactivated {cur.rowcount} stale rows for user_id={user_id}")
    finally:
        conn.close()

    return event