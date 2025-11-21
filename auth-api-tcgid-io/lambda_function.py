import json
import logging
from os import environ
from typing import Dict, Any, Union
from boto3.session import Session
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

session = Session()
cognito = session.client("cognito-idp", region_name=environ.get('APP_REGION'))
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

secrets = APISecrets()

def sign_up_user(first_name: str, last_name: str, email: str, password: str) -> dict:

    if not secrets.CLIENT_ID:
        raise ValueError("Cognito client_id not provided and COGNITO_USER_POOL_CLIENT_ID is not set")

    try:
        resp = cognito.sign_up(
            ClientId=secrets.CLIENT_ID,
            Username=email,  
            Password=password,
            UserAttributes=[
                {"Name": "given_name", "Value": first_name},
                {"Name": "family_name", "Value": last_name},
                {"Name": "email", "Value": email},
                {"Name": "custom:user-type", "Value": "demo"},
            ],
        )

        return {
            "user_sub": resp.get("UserSub"),
            "user_confirmed": resp.get("UserConfirmed", False),
            "code_delivery_details": resp.get("CodeDeliveryDetails")
        }

    except cognito.exceptions.UsernameExistsException:
        raise APIError(status_code=400, message="User already exists", success=False)
    except cognito.exceptions.InvalidPasswordException as e:
        raise APIError(status_code=400, message=f"Invalid password: {e.response['Error'].get('Message', 'Password policy failed')}", success=False)
    except ClientError as e:
        raise APIError(status_code=500, message=f"AWS error: {e.response['Error'].get('Message', str(e))}", success=False)

def verify_user_email(email: str, code: str) -> dict:

    if not secrets.CLIENT_ID:
        raise ValueError("Cognito client_id not provided and COGNITO_USER_POOL_CLIENT_ID is not set")

    try:
        cognito.confirm_sign_up(
            ClientId=secrets.CLIENT_ID,
            Username=email,
            ConfirmationCode=code,
        )

        return {
            "message": "Email verified successfully",
            "email": email
        }

    except cognito.exceptions.CodeMismatchException:
        raise APIError(
            status_code=400,
            message="Invalid verification code",
            success=False
        )

    except cognito.exceptions.ExpiredCodeException:
        raise APIError(
            status_code=400,
            message="Verification code has expired",
            success=False
        )

    except cognito.exceptions.UserNotFoundException:
        raise APIError(
            status_code=404,
            message="User not found",
            success=False
        )

    except cognito.exceptions.NotAuthorizedException as e:
        # This often means the user is already confirmed
        msg = e.response["Error"].get("Message", "Not authorized")
        raise APIError(
            status_code=400,
            message=msg,
            success=False
        )

    except ClientError as e:
        raise APIError(
            status_code=500,
            message=f"AWS error: {e.response['Error'].get('Message', str(e))}",
            success=False
        )

def login_user(email: str, password: str) -> dict:

    if not secrets.CLIENT_ID:
        raise ValueError("Cognito client_id not provided and COGNITO_USER_POOL_CLIENT_ID is not set")

    try:
        resp = cognito.initiate_auth(
            ClientId=secrets.CLIENT_ID,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={
                "USERNAME": email,
                "PASSWORD": password,
            },
        )

        if "ChallengeName" in resp and resp["ChallengeName"] != "NEW_PASSWORD_REQUIRED":
            raise APIError(
                status_code=400,
                message=f"Unsupported auth challenge: {resp['ChallengeName']}",
                success=False
            )

        auth_result = resp.get("AuthenticationResult", {})

        if not auth_result:
            raise APIError(
                status_code=500,
                message="Authentication failed: no tokens returned",
                success=False
            )

        return {
            "access_token": auth_result.get("AccessToken"),
            "id_token": auth_result.get("IdToken"),
            "refresh_token": auth_result.get("RefreshToken"),
            "expires_in": auth_result.get("ExpiresIn"),
            "token_type": auth_result.get("TokenType"),
        }

    except cognito.exceptions.UserNotConfirmedException:
        raise APIError(
            status_code=403,
            message="User is not confirmed. Please verify your email before logging in.",
            success=False
        )

    except cognito.exceptions.NotAuthorizedException:
        raise APIError(
            status_code=401,
            message="Incorrect email or password",
            success=False
        )

    except cognito.exceptions.UserNotFoundException:
        raise APIError(
            status_code=401,
            message="Incorrect email or password",
            success=False
        )

    except ClientError as e:
        raise APIError(
            status_code=500,
            message=f"AWS error: {e.response['Error'].get('Message', str(e))}",
            success=False
        )

def request_password_reset(email: str) -> dict:

    if not secrets.CLIENT_ID:
        raise ValueError("Cognito client_id not provided and COGNITO_USER_POOL_CLIENT_ID is not set")

    try:
        resp = cognito.forgot_password(
            ClientId=secrets.CLIENT_ID,
            Username=email
        )

        return {
            "message": "Password reset code sent",
            "code_delivery_details": resp.get("CodeDeliveryDetails")
        }

    except cognito.exceptions.UserNotFoundException:
        raise APIError(
            status_code=200,
            message="If an account with that email exists, a reset code has been sent.",
            success=True
        )

    except cognito.exceptions.UserNotConfirmedException:
        raise APIError(
            status_code=403,
            message="User is not confirmed. Please verify your email before resetting the password.",
            success=False
        )

    except cognito.exceptions.LimitExceededException:
        raise APIError(
            status_code=429,
            message="Too many password reset attempts. Please try again later.",
            success=False
        )

    except ClientError as e:
        raise APIError(
            status_code=500,
            message=f"AWS error: {e.response['Error'].get('Message', str(e))}",
            success=False
        )

def confirm_password_reset(email: str, reset_code: str, new_password: str) -> dict:

    if not secrets.CLIENT_ID:
        raise ValueError("Cognito client_id not provided and COGNITO_USER_POOL_CLIENT_ID is not set")

    try:
        cognito.confirm_forgot_password(
            ClientId=secrets.CLIENT_ID,
            Username=email,
            ConfirmationCode=reset_code,
            Password=new_password
        )

        return {
            "message": "Password has been reset successfully",
            "email": email
        }

    except cognito.exceptions.CodeMismatchException:
        raise APIError(
            status_code=400,
            message="Invalid reset code",
            success=False
        )

    except cognito.exceptions.ExpiredCodeException:
        raise APIError(
            status_code=400,
            message="Reset code has expired",
            success=False
        )

    except cognito.exceptions.UserNotFoundException:
        raise APIError(
            status_code=400,
            message="Invalid reset request",
            success=False
        )

    except cognito.exceptions.InvalidPasswordException as e:
        raise APIError(
            status_code=400,
            message=f"Invalid password: {e.response['Error'].get('Message', 'Password policy failed')}",
            success=False
        )

    except ClientError as e:
        raise APIError(
            status_code=500,
            message=f"AWS error: {e.response['Error'].get('Message', str(e))}",
            success=False
        )

def lambda_handler(event, context):
    logger.info(f"Event: {json.dumps(event, indent=4, default=str)}")
    success, status_code, data = False, 500, "Internal Server Error"
    try:
        if event.get('httpMethod') == 'OPTIONS':
            return {
                'statusCode': 200,
                'headers': {
                    'Content-Type': 'application/json',
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS',
                    'Access-Control-Allow-Headers': 'Content-Type, Authorization, X-Requested-With',
                    'Access-Control-Max-Age': '3600'
                },
                'body': ''
            }
        
        elif event.get('path') == '/auth/signup' and event.get('httpMethod') == 'POST':
            body = json.loads(event.get('body', '{}'))
            first_name = body.get('first_name')
            last_name = body.get('last_name')
            email = body.get('email')
            password = body.get('password')
            data = sign_up_user(first_name, last_name, email, password)
            success, status_code = True, 201

        elif event.get('path') == '/auth/verify' and event.get('httpMethod') == 'POST':
            body = json.loads(event.get('body', '{}'))
            email = body.get('email')
            code = body.get('code')
            data = verify_user_email(email, code)
            success, status_code = True, 200
        
        elif event.get('path') == '/auth/login' and event.get('httpMethod') == 'POST':
            body = json.loads(event.get('body', '{}'))
            email = body.get('email')
            password = body.get('password')
            data = login_user(email, password)
            success, status_code = True, 200

        elif event.get('path') == '/auth/forgot-password' and event.get('httpMethod') == 'POST':
            body = json.loads(event.get('body', '{}'))
            email = body.get('email')
            data = request_password_reset(email)
            success = isinstance(data, dict) and data.get("message") is not None
            status_code = 200

        elif event.get('path') == '/auth/reset-password' and event.get('httpMethod') == 'POST':
            body = json.loads(event.get('body', '{}'))
            email = body.get('email')
            reset_code = body.get('code')
            new_password = body.get('password')
            data = confirm_password_reset(email, reset_code, new_password)
            success, status_code = True, 200

        else:
            success, status_code, data = True, 200, event

    except APIError as e:
        success, status_code, data = e.success, e.status_code, e.message
    except Exception as e:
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
