import json
import logging
from os import environ
from typing import Dict, Any, Union
from contextlib import closing
from boto3.session import Session
from botocore.exceptions import ClientError
from datetime import datetime
from datetime import timedelta, timezone
from urllib.parse import urlencode
import jwt
import base64
import requests
import psycopg2
import psycopg2.extras

logger = logging.getLogger()
logger.setLevel(logging.INFO)

session = Session()
secrets_manager = session.client(service_name='secretsmanager', region_name=environ.get('APP_REGION'))

class APIError(Exception):
    def __init__(self, status_code: int = 500, 
    message: Union[Dict[str, Any], str] = 'Internal Server Error', 
    success: bool = False):
        self.status_code = status_code
        self.message = message
        self.success = success
        super().__init__(self.message)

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
    """
    Returns a database connection. Use with contextlib.closing() for proper cleanup.
    """
    return psycopg2.connect(
        host=secrets.DB_HOST,
        dbname=secrets.DB_NAME,
        user=secrets.DB_USER,
        password=secrets.DB_PASSWORD,
        connect_timeout=3,
    )

def upsert_user_ebay_account(
    user_id: str,
    ebay_username: str,
    ebay_user_id: str,
    scope: str,
    access_token: str,
    access_expires_at,
    refresh_token: str,
    refresh_expires_at,
    conn
):

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO user_ebay_accounts
                (user_id, ebay_username, ebay_user_id, scope, access_token_encrypted, access_token_expires_at, refresh_token_encrypted, refresh_token_expires_at, status, created_at, updated_at)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, 'active', NOW(), NOW())
            ON CONFLICT (user_id) DO UPDATE SET
                ebay_username = EXCLUDED.ebay_username,
                ebay_user_id = EXCLUDED.ebay_user_id,
                scope = EXCLUDED.scope,
                access_token_encrypted = EXCLUDED.access_token_encrypted,
                access_token_expires_at = EXCLUDED.access_token_expires_at,
                refresh_token_encrypted = EXCLUDED.refresh_token_encrypted,
                refresh_token_expires_at = EXCLUDED.refresh_token_expires_at,
                status = 'active',
                updated_at = NOW()
            """,
            (user_id, ebay_username, ebay_user_id, scope, access_token, access_expires_at, refresh_token, refresh_expires_at)
        )
        conn.commit()

def decode_ebay_state(state: str) -> str:
    try:
        payload = jwt.decode(state, secrets.JWT_SECRET, algorithms=['HS256'])
    except jwt.InvalidTokenError:
        raise APIError(status_code=400, message='Invalid state parameter', success=False)
    uid = payload.get('uid')
    ts = payload.get('ts')
    if not uid or not ts:
        raise APIError(400, 'Invalid state parameter', False)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    if now_ts - int(ts) > 600:
        raise APIError(400, 'State parameter expired', False)
    return uid

def generate_ebay_state(user_id: str) -> str:

    payload = {
        'uid': str(user_id),
        'ts': int(datetime.now(timezone.utc).timestamp())
    }
    return jwt.encode(payload, secrets.JWT_SECRET, algorithm='HS256')

secrets = APISecrets()

def lambda_handler(event, context):
    logger.info(f"=== LAMBDA INVOCATION START ===")
    logger.info(f"Full event: {json.dumps(event, indent=2, default=str)}")
    success, status_code, data = False, 500, "Internal Server Error"

    try:
        if event.get('httpMethod') == 'OPTIONS':
            return {
                'statusCode': 200,
                'headers': {
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS',
                    'Access-Control-Allow-Headers': 'Content-Type, Authorization, X-Requested-With, x-authorization-token',
                    'Access-Control-Max-Age': '3600'
                },
                'body': ''
            }

        path = event.get('path')
        http_method = event.get('httpMethod')
        is_callback = path == '/integrations/ebay/callback'
        
        logger.info(f"Request path: {path}, method: {http_method}, is_callback: {is_callback}")
        
        if not is_callback:
            user_id = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("sub")

            if not user_id:
                logger.warning("eBay OAuth start failed: No user_id found in claims")
                raise APIError(status_code=401, message='Unauthorized', success=False)
            
            logger.info(f"Extracted user_id from claims: {user_id}")

        if path == '/integrations/ebay' and event.get('httpMethod') == 'GET':
            logger.info(f"Fetching eBay account for user_id: {user_id}")
            with closing(get_db_conn()) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT
                            id,
                            user_id,
                            ebay_username,
                            ebay_user_id,
                            access_token_expires_at,
                            refresh_token_expires_at,
                            created_at,
                            updated_at
                        FROM user_ebay_accounts
                        WHERE user_id = %s
                        AND status = 'active'
                        """,
                        (user_id,)
                    )
                    row = cur.fetchone()
            if not row:
                data = None
                success = True
                status_code = 200
            else:
                if row.get('id'):
                    row['id'] = str(row['id'])
                if row.get('user_id'):
                    row['user_id'] = str(row['user_id'])
                if row.get('access_token_expires_at'):
                    row['access_token_expires_at'] = row['access_token_expires_at'].isoformat()
                if row.get('refresh_token_expires_at'):
                    row['refresh_token_expires_at'] = row['refresh_token_expires_at'].isoformat()
                if row.get('created_at'):
                    row['created_at'] = row['created_at'].isoformat()
                if row.get('updated_at'):
                    row['updated_at'] = row['updated_at'].isoformat()
                data = dict(row)
                success = True
                status_code = 200
        
        elif path == '/integrations/ebay' and http_method == 'DELETE':
            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)

            with closing(get_db_conn()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE user_ebay_accounts
                        SET status = 'inactive',
                            updated_at = NOW()
                        WHERE user_id = %s
                          AND status = 'active'
                        """,
                        (user_id,)
                    )
                    conn.commit()

            data = "eBay integration disconnected"
            success = True
            status_code = 200
            
        elif path == '/integrations/ebay/start' and http_method == 'GET':
            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)

            logger.info("Starting eBay OAuth flow - /integrations/ebay/start")
            logger.info(f"Request headers: {json.dumps({k: v for k, v in event.get('headers', {}).items() if k.lower() != 'authorization'}, default=str)}")
            logger.info(f"Generating eBay state parameter for user_id: {user_id}")
            state = generate_ebay_state(user_id)
            logger.info(f"Generated state parameter (length: {len(state)})")
            
            scopes = [
                "https://api.ebay.com/oauth/api_scope",
                "https://api.ebay.com/oauth/api_scope/sell.inventory",
                "https://api.ebay.com/oauth/api_scope/sell.account",
                "https://api.ebay.com/oauth/api_scope/sell.fulfillment",
                "https://api.ebay.com/oauth/api_scope/commerce.identity.readonly"
            ]
            scope_str = " ".join(scopes)
            logger.info(f"Requested scopes: {scope_str}")
            
            params = {
                "client_id": secrets.EBAY_CLIENT_ID,
                "redirect_uri": secrets.EBAY_RUNAME,
                "response_type": "code",
                "scope": scope_str,
                "state": state
            }
            logger.info(f"OAuth parameters prepared (client_id present: {bool(secrets.EBAY_CLIENT_ID)}, redirect_uri present: {bool(secrets.EBAY_RUNAME)})")
            
            auth_url = "https://auth.ebay.com/oauth2/authorize?" + urlencode(params)
            logger.info(f"Generated authorization URL (length: {len(auth_url)})")
            logger.info(f"eBay OAuth start successful for user_id: {user_id}")
            
            data = {"authorizationUrl": auth_url}
            status_code = 200
            success = True
        
        elif path == '/integrations/ebay/callback' and http_method == 'GET':
            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)

            logger.info("=== CALLBACK ENDPOINT MATCHED ===")
            logger.info("Processing eBay OAuth callback - /integrations/ebay/callback")
            params = event.get('queryStringParameters') or {}
            logger.info(f"Query parameters received: {json.dumps({k: v for k, v in params.items() if k != 'code'}, default=str)}")
            
            if params.get('error'):
                error_description = params.get('error_description', 'No description')
                logger.warning(f"eBay OAuth callback error: {params.get('error')} - {error_description}")
                logger.info("Redirecting to integrations page with denied status")
                return {
                    'statusCode': 302,
                    'headers': {
                        'Location': f"https://tcgid.io/integrations?ebay=denied",
                        'Content-Type': 'application/json',
                        'Access-Control-Allow-Origin': '*',
                        'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS',
                        'Access-Control-Allow-Headers': 'Content-Type, Authorization, X-Requested-With',
                        'Access-Control-Max-Age': '3600'
                    },
                    'body': ''
                }
            
            code = params.get('code')
            state = params.get('state')
            logger.info(f"Extracted code (present: {bool(code)}, length: {len(code) if code else 0})")
            logger.info(f"Extracted state (present: {bool(state)}, length: {len(state) if state else 0})")
            
            if not code or not state:
                logger.error(f"Missing required parameters - code: {bool(code)}, state: {bool(state)}")
                raise APIError(400, 'Missing code or state', False)
            
            logger.info("Decoding eBay state parameter")
            try:
                user_id = decode_ebay_state(state)
                logger.info(f"Successfully decoded state, user_id: {user_id}")
            except APIError as e:
                logger.error(f"Failed to decode state parameter: {str(e)}")
                raise
            
            logger.info("Preparing token exchange request to eBay")
            basic = base64.b64encode(f"{secrets.EBAY_CLIENT_ID}:{secrets.EBAY_CLIENT_SECRET}".encode("utf-8")).decode("utf-8")
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": f"Basic {basic}"
            }
            body = {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": secrets.EBAY_RUNAME
            }
            logger.info(f"Token exchange request prepared (redirect_uri present: {bool(secrets.EBAY_RUNAME)})")
            
            logger.info("Sending token exchange request to eBay API")
            try:
                resp = requests.post("https://api.ebay.com/identity/v1/oauth2/token", headers=headers, data=body, timeout=10)
                logger.info(f"eBay token exchange response status: {resp.status_code}")
            except requests.exceptions.RequestException as e:
                logger.error(f"Request exception during token exchange: {str(e)}")
                raise APIError(502, 'Failed to exchange code with eBay', False)
            
            if resp.status_code != 200:
                logger.error(f"Token exchange failed with status {resp.status_code}, response: {resp.text[:500]}")
                raise APIError(502, 'Failed to exchange code with eBay', False)
            
            logger.info("Token exchange successful, parsing response")
            try:
                resp_json = resp.json()
            except (json.JSONDecodeError, ValueError) as e:
                logger.error(f"Failed to parse token response as JSON: {str(e)}, response text: {resp.text[:500]}")
                raise APIError(502, 'Invalid response from eBay token endpoint', False)
            
            access_token = resp_json.get("access_token")
            expires_in = resp_json.get("expires_in")
            refresh_token = resp_json.get("refresh_token")
            refresh_token_expires_in = resp_json.get("refresh_token_expires_in")
            scope = resp_json.get("scope")
            
            if not access_token:
                logger.error("Missing access_token in token response")
                raise APIError(502, 'Missing access_token in eBay response', False)
            if not refresh_token:
                logger.error("Missing refresh_token in token response")
                raise APIError(502, 'Missing refresh_token in eBay response', False)
            
            try:
                expires_in = int(expires_in) if expires_in is not None else 0
            except (ValueError, TypeError):
                logger.warning(f"Invalid expires_in value: {expires_in}, defaulting to 0")
                expires_in = 0
            
            try:
                refresh_token_expires_in = int(refresh_token_expires_in) if refresh_token_expires_in is not None else 0
            except (ValueError, TypeError):
                logger.warning(f"Invalid refresh_token_expires_in value: {refresh_token_expires_in}, defaulting to 0")
                refresh_token_expires_in = 0
            
            logger.info(f"Token response parsed - access_token present: {bool(access_token)}, expires_in: {expires_in}")
            logger.info(f"refresh_token present: {bool(refresh_token)}, refresh_token_expires_in: {refresh_token_expires_in}")
            logger.info(f"scope type: {type(scope)}, scope value: {scope if isinstance(scope, str) else 'list'}")
            
            if isinstance(scope, list):
                scope = " ".join(scope)
                logger.info(f"Converted scope from list to string: {scope}")
            if not isinstance(scope, str):
                scope = str(scope or "")
                logger.info(f"Converted scope to string: {scope}")

            if not scope:
                requested_scopes = [
                    "https://api.ebay.com/oauth/api_scope",
                    "https://api.ebay.com/oauth/api_scope/sell.inventory",
                    "https://api.ebay.com/oauth/api_scope/sell.account",
                    "https://api.ebay.com/oauth/api_scope/sell.fulfillment",
                    "https://api.ebay.com/oauth/api_scope/commerce.identity.readonly"
                ]
                scope = " ".join(requested_scopes)
                logger.info(f"No scope returned from token endpoint; using requested scopes: {scope}")

            ebay_user_id = None
            ebay_username = None

            logger.info("Fetching eBay user profile via Identity API")
            identity_headers = {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
                "Accept": "application/json"
            }
            try:
                identity_resp = requests.get(
                    "https://apiz.ebay.com/commerce/identity/v1/user/",
                    headers=identity_headers,
                    timeout=10
                )
                logger.info(f"Identity API response status: {identity_resp.status_code}")
                if identity_resp.status_code == 200:
                    identity_json = identity_resp.json()
                    ebay_user_id = identity_json.get("userId")
                    ebay_username = identity_json.get("username")
                    logger.info(f"Fetched eBay user profile - userId: {ebay_user_id}, username: {ebay_username}")
                else:
                    logger.warning(f"Failed to fetch eBay user profile, status: {identity_resp.status_code}, body: {identity_resp.text[:500]}")
            except requests.exceptions.RequestException as e:
                logger.error(f"Exception while calling Identity API: {str(e)}")
            
            access_expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
            refresh_expires_at = datetime.now(timezone.utc) + timedelta(seconds=refresh_token_expires_in)
            logger.info(f"Calculated token expiration times - access: {access_expires_at.isoformat()}, refresh: {refresh_expires_at.isoformat()}")

            logger.info(f"Upserting eBay account for user_id: {user_id}")
            try:
                with closing(get_db_conn()) as conn:
                    upsert_user_ebay_account(
                        user_id,
                        ebay_username,
                        ebay_user_id,
                        scope,
                        access_token,
                        access_expires_at,
                        refresh_token,
                        refresh_expires_at,
                        conn
                    )
                logger.info(f"Successfully upserted eBay account for user_id: {user_id}")
            except Exception as e:
                logger.error(f"Failed to upsert eBay account for user_id {user_id}: {str(e)}")
                raise
            
            logger.info(f"eBay OAuth callback completed successfully for user_id: {user_id}, redirecting to integrations page")

            return {
                'statusCode': 302,
                'headers': {
                    'Location': f"https://tcgid.io/integrations?ebay=connected",
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS',
                    'Access-Control-Allow-Headers': 'Content-Type, Authorization, X-Requested-With',
                    'Access-Control-Max-Age': '3600'
                },
                'body': ''
            }
        
        else:
            raise APIError(status_code=404, message='Not Found', success=False)

    except APIError as e:
        success, status_code, data = e.success, e.status_code, e.message
    except Exception as e:
        logger.exception(f"Unhandled exception in lambda_handler: {str(e)}")
        success, status_code, data = False, 500, "Internal Server Error"
    return {
        'statusCode': status_code,
        'headers': {
            'Content-Type': 'application/json',
            'Access-Control-Allow-Origin': '*',
            'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS',
            'Access-Control-Allow-Headers': 'Content-Type, Authorization, X-Requested-With',
            'Access-Control-Max-Age': '3600'
        },
        'body': json.dumps({'success': success, 'data': data}, indent=4, default=str)
    }
