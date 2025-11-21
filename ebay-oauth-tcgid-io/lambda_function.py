import json
import logging
import time
import base64
import requests
from boto3.session import Session
from botocore.exceptions import ClientError
from os import environ
from datetime import datetime, timezone
import psycopg2
import psycopg2.extras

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

def get_db_conn():
    return psycopg2.connect(
        host=secrets.DB_HOST,
        dbname=secrets.DB_NAME,
        user=secrets.DB_USER,
        password=secrets.DB_PASSWORD,
        connect_timeout=3,
    )

def get_ebay_access_token_from_refresh(refresh_token: str) -> dict:

    if not secrets.EBAY_CLIENT_ID or not secrets.EBAY_CLIENT_SECRET \
    or not secrets.EBAY_REFRESH_URL or not secrets.EBAY_CLIENT_SCOPE:
        raise RuntimeError("EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, EBAY_CLIENT_SCOPE, or EBAY_REFRESH_URL not found")

    basic_auth_str = f"{secrets.EBAY_CLIENT_ID}:{secrets.EBAY_CLIENT_SECRET}".encode("utf-8")
    basic_auth_b64 = base64.b64encode(basic_auth_str).decode("utf-8")

    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": f"Basic {basic_auth_b64}",
    }

    form_data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "scope": secrets.EBAY_CLIENT_SCOPE,
    }

    logger.info("Requesting new eBay access token using refresh token")
    response = requests.post(secrets.EBAY_REFRESH_URL, headers=headers, data=form_data)

    if not response.ok:
        logger.error(
            "eBay token refresh failed",
            extra={
                "status_code": response.status_code,
                "response_text": response.text[:500]
            }
        )
        response.raise_for_status()

    token_data = response.json()

    print(token_data)
    logger.info("Successfully obtained new eBay access token")
    return token_data

def get_ebay_account_info(user_id: str, conn) -> dict:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT 
                user_id,
                access_token_encrypted as access_token,
                refresh_token_encrypted as refresh_token,
                EXTRACT(EPOCH FROM access_token_expires_at)::INTEGER as access_token_expiry,
                EXTRACT(EPOCH FROM refresh_token_expires_at)::INTEGER as refresh_token_expiry,
                ebay_username,
                ebay_user_id,
                scope,
                status
            FROM user_ebay_accounts 
            WHERE user_id = %s
            LIMIT 1
            """,
            (user_id,)
        )
        row = cur.fetchone()
        if not row:
            return None
        
        result = dict(row)
        if result.get('user_id'):
            result['user_id'] = str(result['user_id'])
        
        return result

def get_current_unix_timestamp() -> int:
    return int(time.time())

def update_ebay_access_token(user_id: str, access_token: str, access_token_expiry: int, conn) -> bool:
    try:
        expiry_timestamp = datetime.fromtimestamp(access_token_expiry, tz=timezone.utc)
        
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_ebay_accounts 
                SET access_token_encrypted = %s, 
                    access_token_expires_at = %s,
                    updated_at = NOW()
                WHERE user_id = %s
                """,
                (access_token, expiry_timestamp, user_id)
            )
            conn.commit()
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"Failed to update access token for user {user_id}: {str(e)}")
        conn.rollback()
        return False

secrets = APISecrets()

def lambda_handler(event, context):
    logger.info(f"Event: {json.dumps(event, indent=4, default=str)}")
    success, data, status_code = False, "Internal Server Error", 500
    
    try:
        user_id = event.get('user_id')
        
        with get_db_conn() as conn:
            info = get_ebay_account_info(user_id, conn)
            print(user_id)
            
            if not info or not user_id:
                success, data, status_code = False, "No eBay account info found or user ID not found", 404
            else:
                access_token_expiry = int(info.get('access_token_expiry', 0))
                refresh_token_expiry = int(info.get('refresh_token_expiry', 0))
                current_time = get_current_unix_timestamp()
                
                if (current_time + 60) >= access_token_expiry:
                    token_data = get_ebay_access_token_from_refresh(info.get('refresh_token'))
                    new_expiry = current_time + int(token_data.get('expires_in', 7200))
                    if update_ebay_access_token(user_id, token_data.get('access_token'), new_expiry, conn):
                        success, data, status_code = True, {'user_id': user_id, 'access_token': token_data.get('access_token'), 'access_token_expiry': new_expiry}, 200
                    else:
                        success, data, status_code = False, "Failed to update access token", 500
                elif (current_time + 60) >= refresh_token_expiry:
                    success, data, status_code = False, "eBay credentials are expired", 401
                else:
                    success, data, status_code = True, {'user_id': user_id, 'access_token': info.get('access_token'), 'access_token_expiry': access_token_expiry}, 200
            
            sync_id = event.get("sync_id")
            if sync_id:
                data["sync_id"] = sync_id
    except Exception as e:
        logger.error(f"Error: {str(e)}", exc_info=True)
        success, data, status_code = False, str(e), 500
    finally:
        if success and isinstance(data, dict):
            return data
        else:
            raise Exception(f"eBay OAuth failed: {data}")