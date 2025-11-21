import json
import logging
from os import environ
from os.path import splitext
from typing import Dict, Any, Union, Tuple, List
from contextlib import closing
from uuid import uuid4
from boto3.session import Session
from botocore.exceptions import BotoCoreError, ClientError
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
stepfunctions = session.client(service_name='stepfunctions', region_name=environ.get('APP_REGION'))
lambda_client = session.client(service_name='lambda', region_name=environ.get('APP_REGION'))
s3_client = session.client(service_name='s3', region_name=environ.get('APP_REGION'))

EBAY_CREATE_OR_REPLACE_URL = 'https://api.ebay.com/sell/inventory/v1/inventory_item/{sku}'
MAX_LIST_LIMIT = 200
MAX_UPLOAD_FILES = 24
UPLOAD_ACTION = 'INVENTORY-IMAGE-UPLOAD'

IMAGE_EXTENSIONS = {
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.png': 'image/png',
    '.gif': 'image/gif',
    '.webp': 'image/webp',
    '.bmp': 'image/bmp',
    '.tiff': 'image/tiff',
    '.tif': 'image/tiff',
    '.svg': 'image/svg+xml',
    '.ico': 'image/x-icon'
}

DB_COLUMNS = [
    'id',
    'user_id',
    'sku',
    'condition',
    'condition_description',
    'locale',
    'group_ids',
    'inventory_item_group_keys',
    'availability',
    'condition_descriptors',
    'package_weight_and_size',
    'product_aspects',
    'product_brand',
    'product_description',
    'product_ean',
    'product_epid',
    'product_image_urls',
    'product_isbn',
    'product_mpn',
    'product_subtitle',
    'product_title',
    'product_upc',
    'product_video_ids'
]

IMMUTABLE_COLUMNS = {'id', 'user_id', 'sku'}
UPDATE_COLUMNS = [column for column in DB_COLUMNS if column not in IMMUTABLE_COLUMNS]
JSONB_COLUMNS = {
    'availability',
    'condition_descriptors',
    'package_weight_and_size',
    'product_aspects'
}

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

    return psycopg2.connect(
        host=secrets.DB_HOST,
        dbname=secrets.DB_NAME,
        user=secrets.DB_USER,
        password=secrets.DB_PASSWORD,
        connect_timeout=3,
    )

secrets = APISecrets()

def get_image_content_type(filename: str) -> str:
    if not filename or not filename.strip():
        raise ValueError("Filename is required")
    _, ext = splitext(filename.lower().strip())
    content_type = IMAGE_EXTENSIONS.get(ext)
    if not content_type:
        raise ValueError(
            f"Invalid image extension: {ext}. Supported formats: {', '.join(IMAGE_EXTENSIONS.keys())}"
        )
    return content_type

def generate_presigned_upload_url(
    user_id: str,
    inventory_id: str,
    upload_id: str,
    filename: str,
    action: str
) -> str:
    try:
        content_type = get_image_content_type(filename)
    except ValueError as exc:
        raise APIError(status_code=400, message=str(exc), success=False) from exc
    
    s3_key = f"user-uploads/{user_id}/raw/{filename}"
    metadata = {
        'user-id': user_id,
        'inventory-id': inventory_id,
        'upload-id': upload_id,
        'action': action
    }
    try:
        return s3_client.generate_presigned_url(
            'put_object',
            Params={
                'Bucket': secrets.USER_UPLOADS_BUCKET,
                'Key': s3_key,
                'Metadata': metadata,
                'ContentType': content_type
            },
            ExpiresIn=3600
        )
    except ClientError as exc:
        logger.error("Error generating presigned URL", exc_info=True)
        raise APIError(
            status_code=500,
            message='Unable to generate upload URL',
            success=False
        ) from exc

def build_destination_urls(user_id: str, upload_id: str) -> Dict[str, str]:
    base = f"https://cdn.tcgid.io/user-uploads/{user_id}/{upload_id}"
    return {
        "master": f"{base}/master.png",
        "1600": f"{base}/1600.png",
        "600": f"{base}/600.png",
        "300": f"{base}/300.png",
        "120": f"{base}/120.png"
    }

def update_product_image_list(
    existing_urls: Union[List[str], str, None],
    new_urls: List[str],
    max_images: int = MAX_UPLOAD_FILES
) -> List[str]:
    urls: List[str] = []
    if isinstance(existing_urls, list):
        urls = [url for url in existing_urls if isinstance(url, str) and url]
    elif isinstance(existing_urls, str):
        value = existing_urls.strip()
        if value:
            try:
                parsed = json.loads(value)
                if isinstance(parsed, list):
                    urls = [url for url in parsed if isinstance(url, str) and url]
                else:
                    urls = [value]
            except json.JSONDecodeError:
                urls = [value]
    for url in new_urls:
        if not url:
            continue
        urls.append(url)
        while len(urls) > max_images:
            urls.pop(0)
    return urls

def extract_filenames_from_event(event: Dict[str, Any], max_files: int = MAX_UPLOAD_FILES) -> List[str]:
    filenames: List[str] = []
    multi_params = event.get('multiValueQueryStringParameters') or {}
    if multi_params.get('filename'):
        filenames.extend(
            [value.strip() for value in multi_params['filename'] if isinstance(value, str) and value.strip()]
        )
    else:
        query_params = event.get('queryStringParameters') or {}
        value = query_params.get('filename') if isinstance(query_params, dict) else None
        if isinstance(value, str):
            parts = [part.strip() for part in value.split(',')]
            filenames.extend([part for part in parts if part])
    filenames = [filename for filename in filenames if filename]
    if not filenames:
        raise APIError(status_code=400, message='At least one filename query parameter is required', success=False)
    if len(filenames) > max_files:
        raise APIError(
            status_code=400,
            message=f'You can upload up to {max_files} images at a time',
            success=False
        )
    return filenames

def get_ebay_access_token(user_id: str) -> str:

    logger.info(f"Requesting eBay access token for user_id: {user_id}")
    invocation_payload = json.dumps({'user_id': user_id}).encode('utf-8')
    try:
        response = lambda_client.invoke(
            FunctionName='ebay-oauth-tcgid-io',
            InvocationType='RequestResponse',
            Payload=invocation_payload
        )
    except (ClientError, BotoCoreError) as e:
        logger.error(f"Failed to invoke ebay-oauth-tcgid-io Lambda: {str(e)}")
        raise APIError(
            status_code=502,
            message='Unable to retrieve eBay access token',
            success=False
        )
    
    payload_stream = response.get('Payload')
    payload_bytes = payload_stream.read() if payload_stream else b''
    payload_text = payload_bytes.decode('utf-8') if payload_bytes else ''
    
    if response.get('FunctionError'):
        logger.error(
            "ebay-oauth-tcgid-io Lambda returned an error",
            extra={'function_error': response.get('FunctionError'), 'payload': payload_text[:500]}
        )
        raise APIError(
            status_code=502,
            message='Unable to retrieve eBay access token',
            success=False
        )
    
    try:
        payload_json = json.loads(payload_text or '{}')
    except json.JSONDecodeError:
        logger.error("Failed to parse response from ebay-oauth-tcgid-io Lambda")
        raise APIError(
            status_code=502,
            message='Invalid response from eBay OAuth service',
            success=False
        )
    
    access_token = payload_json.get('access_token')
    if not access_token:
        logger.error("eBay OAuth Lambda response missing access_token", extra={'response': payload_json})
        raise APIError(
            status_code=502,
            message='eBay OAuth service did not return an access token',
            success=False
        )
    
    logger.info("Successfully retrieved eBay access token")
    return access_token

def normalize_locale(locale_value: Union[str, None]) -> Dict[str, str]:

    stored_locale = locale_value or 'en_US'
    header_locale = stored_locale.replace('_', '-')
    return {
        'stored': stored_locale,
        'header': header_locale
    }

def build_inventory_request(body: Dict[str, Any]) -> Dict[str, Any]:
 
    inventory_item: Dict[str, Any] = {}
    
    optional_fields = [
        'availability',
        'condition',
        'conditionDescription',
        'conditionDescriptors',
        'packageWeightAndSize',
        'product',
        'groupIds',
        'inventoryItemGroupKeys'
    ]
    
    for field in optional_fields:
        value = body.get(field)
        if value is not None:
            inventory_item[field] = value
    
    return inventory_item

def to_jsonb(value: Any):

    if value is None:
        return None
    return psycopg2.extras.Json(value)

def prepare_column_values(record: Dict[str, Any], columns):
    return [
        to_jsonb(record.get(column)) if column in JSONB_COLUMNS else record.get(column)
        for column in columns
    ]

def apply_product_updates(record: Dict[str, Any], product_updates: Dict[str, Any]) -> bool:
    changed = False
    product_field_map = {
        'title': 'product_title',
        'product_title': 'product_title',
        'description': 'product_description',
        'product_description': 'product_description',
        'brand': 'product_brand',
        'product_brand': 'product_brand',
        'ean': 'product_ean',
        'product_ean': 'product_ean',
        'epid': 'product_epid',
        'product_epid': 'product_epid',
        'imageUrls': 'product_image_urls',
        'image_urls': 'product_image_urls',
        'product_image_urls': 'product_image_urls',
        'isbn': 'product_isbn',
        'product_isbn': 'product_isbn',
        'mpn': 'product_mpn',
        'product_mpn': 'product_mpn',
        'subtitle': 'product_subtitle',
        'product_subtitle': 'product_subtitle',
        'upc': 'product_upc',
        'product_upc': 'product_upc',
        'videoIds': 'product_video_ids',
        'video_ids': 'product_video_ids',
        'product_video_ids': 'product_video_ids',
        'aspects': 'product_aspects',
        'product_aspects': 'product_aspects'
    }
    for key, column in product_field_map.items():
        if key in product_updates:
            record[column] = product_updates[key]
            changed = True
    return changed

def apply_inventory_updates(existing_record: Dict[str, Any], updates: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    updated_record = existing_record.copy()
    has_changes = False
    
    top_level_map = {
        'condition': 'condition',
        'conditionDescription': 'condition_description',
        'condition_description': 'condition_description',
        'locale': 'locale',
        'groupIds': 'group_ids',
        'group_ids': 'group_ids',
        'inventoryItemGroupKeys': 'inventory_item_group_keys',
        'inventory_item_group_keys': 'inventory_item_group_keys',
        'availability': 'availability',
        'conditionDescriptors': 'condition_descriptors',
        'condition_descriptors': 'condition_descriptors',
        'packageWeightAndSize': 'package_weight_and_size',
        'package_weight_and_size': 'package_weight_and_size'
    }
    
    for key, column in top_level_map.items():
        if key in updates:
            updated_record[column] = updates[key]
            has_changes = True
    
    for column in UPDATE_COLUMNS:
        if column in updates:
            updated_record[column] = updates[column]
            has_changes = True
    
    product_updates = updates.get('product')
    if isinstance(product_updates, dict):
        if apply_product_updates(updated_record, product_updates):
            has_changes = True
    
    return updated_record, has_changes

def build_inventory_payload_from_record(record: Dict[str, Any]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    
    if record.get('locale'):
        payload['locale'] = record['locale']
    if record.get('availability'):
        payload['availability'] = record['availability']
    if record.get('condition'):
        payload['condition'] = record['condition']
    if record.get('condition_description') is not None:
        payload['conditionDescription'] = record['condition_description']
    if record.get('condition_descriptors'):
        payload['conditionDescriptors'] = record['condition_descriptors']
    if record.get('package_weight_and_size'):
        payload['packageWeightAndSize'] = record['package_weight_and_size']
    if record.get('group_ids'):
        payload['groupIds'] = record['group_ids']
    if record.get('inventory_item_group_keys'):
        payload['inventoryItemGroupKeys'] = record['inventory_item_group_keys']
    
    product: Dict[str, Any] = {}
    if record.get('product_title'):
        product['title'] = record['product_title']
    if record.get('product_description'):
        product['description'] = record['product_description']
    if record.get('product_brand'):
        product['brand'] = record['product_brand']
    if record.get('product_ean'):
        product['ean'] = record['product_ean']
    if record.get('product_epid'):
        product['epid'] = record['product_epid']
    if record.get('product_image_urls'):
        product['imageUrls'] = record['product_image_urls']
    if record.get('product_isbn'):
        product['isbn'] = record['product_isbn']
    if record.get('product_mpn'):
        product['mpn'] = record['product_mpn']
    if record.get('product_subtitle'):
        product['subtitle'] = record['product_subtitle']
    if record.get('product_upc'):
        product['upc'] = record['product_upc']
    if record.get('product_video_ids'):
        product['videoIds'] = record['product_video_ids']
    if record.get('product_aspects'):
        product['aspects'] = record['product_aspects']
    
    if product:
        payload['product'] = product
    
    return payload

def initialize_record(user_id: str, sku: str, locale: str) -> Dict[str, Any]:
    record = {column: None for column in DB_COLUMNS}
    record['id'] = sku
    record['user_id'] = user_id
    record['sku'] = sku
    record['locale'] = locale
    return record

def extract_sku_from_path(normalized_path: str, proxy_value: Union[str, None]) -> str:
    path_segments = normalized_path.split('/')
    path_sku = path_segments[2] if len(path_segments) > 2 else ''
    candidate = proxy_value or path_sku
    return candidate.split('/')[-1] if candidate else ''

def parse_json_body(event, *, require_non_empty: bool = False, empty_error: str = 'Request body cannot be empty') -> Dict[str, Any]:
    raw_body = event.get('body')
    if raw_body is None:
        raise APIError(status_code=400, message='Request body is required', success=False)
    try:
        body = json.loads(raw_body)
    except json.JSONDecodeError:
        raise APIError(status_code=400, message='Invalid JSON payload', success=False)
    if not isinstance(body, dict):
        raise APIError(status_code=400, message='Request body must be a JSON object', success=False)
    if require_non_empty and not body:
        raise APIError(status_code=400, message=empty_error, success=False)
    return body

def fetch_inventory_record(user_id: str, sku: str, active_only: bool = True) -> Union[Dict[str, Any], None]:
    query = """
        SELECT *
        FROM ebay_ingestion
        WHERE user_id = %s AND sku = %s
    """
    if active_only:
        query += " AND active = true"
    query += " LIMIT 1"
    with closing(get_db_conn()) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(query, (user_id, sku))
            row = cur.fetchone()
            return dict(row) if row else None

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

        path = event.get('path') or ''
        http_method = event.get('httpMethod')
        path_parameters = event.get('pathParameters') or {}
        proxy_value = path_parameters.get('proxy')
        normalized_path = path.rstrip('/') or '/'
        if isinstance(proxy_value, str):
            proxy_value = proxy_value.rstrip('/')
        user_id = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("sub")
        
        if not user_id:
            raise APIError(status_code=401, message='Unauthorized', success=False)

        logger.info(f"Request path: {path}, method: {http_method}")
        
        if normalized_path == '/inventory' and http_method == 'GET':
            logger.info(f"Fetching eBay inventory for user_id: {user_id}")
            
            query_params = event.get('queryStringParameters') or {}
            limit = int(query_params.get('limit', 50))
            offset = int(query_params.get('offset', 0))
            
            limit = min(MAX_LIST_LIMIT, max(1, limit))
            offset = max(0, offset)
            
            logger.info(f"Query params - limit: {limit}, offset: {offset}")
            
            with closing(get_db_conn()) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT COUNT(*) as total
                        FROM ebay_ingestion
                        WHERE user_id = %s AND active = true
                        """,
                        (user_id,)
                    )
                    total_result = cur.fetchone()
                    total = total_result['total'] if total_result else 0
                    
                    cur.execute(
                        """
                        SELECT *
                        FROM ebay_ingestion
                        WHERE user_id = %s AND active = true
                        ORDER BY id
                        LIMIT %s OFFSET %s
                        """,
                        (user_id, limit, offset)
                    )
                    rows = cur.fetchall()
                    
                    records = [dict(row) for row in rows]
            
            previous_offset = max(0, offset - limit)
            next_offset = offset + limit
            
            if offset > 0:
                prev_params = {'limit': limit, 'offset': previous_offset}
                previous = f"/inventory?{urlencode(prev_params)}"
            else:
                previous = None
            
            if next_offset < total:
                next_params = {'limit': limit, 'offset': next_offset}
                next_path = f"/inventory?{urlencode(next_params)}"
            else:
                next_path = None
            
            data = {
                "metadata": {
                    "previous": previous,
                    "next": next_path,
                    "total": total
                },
                "records": records
            }
            
            success = True
            status_code = 200
        
        elif normalized_path == '/inventory' and http_method == 'POST':

            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)


            logger.info(f"Creating eBay inventory item for user_id: {user_id}")
            
            body = parse_json_body(event, require_non_empty=True, empty_error='Request body cannot be empty')
            
            inventory_id = str(uuid4())
            logger.info(f"Generated inventory_id {inventory_id} for new item")
            
            locale_info = normalize_locale(body.get('locale'))
            base_record = initialize_record(user_id, inventory_id, locale_info['stored'])
            updated_record, _ = apply_inventory_updates(base_record, body)
            updated_locale_info = normalize_locale(updated_record.get('locale'))
            updated_record['locale'] = updated_locale_info['stored']
            
            ebay_payload = build_inventory_payload_from_record(updated_record)
            logger.info(f"Sending inventory create request to eBay: {json.dumps(ebay_payload, indent=2)}")
            
            access_token = get_ebay_access_token(user_id)
            
            headers = {
                'Content-Language': updated_locale_info['header'],
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'Authorization': f'Bearer {access_token}'
            }
            
            ebay_url = EBAY_CREATE_OR_REPLACE_URL.format(sku=inventory_id)
            try:
                ebay_response = requests.put(
                    ebay_url,
                    headers=headers,
                    json=ebay_payload,
                    timeout=30
                )
            except requests.RequestException as e:
                logger.error(f"Network error when calling eBay inventory API: {str(e)}")
                raise APIError(
                    status_code=502,
                    message='Failed to reach eBay inventory service',
                    success=False
                )
            
            logger.info(f"eBay API responded with status {ebay_response.status_code}")
            if ebay_response.status_code not in (200, 201, 204):
                error_detail = ''
                try:
                    error_payload = ebay_response.json()
                    errors = error_payload.get('errors') if isinstance(error_payload, dict) else None
                    if errors:
                        error_detail = '; '.join(
                            filter(
                                None,
                                [err.get('longMessage') or err.get('message') for err in errors]
                            )
                        )
                except ValueError:
                    error_payload = ebay_response.text
                logger.error(
                    "eBay API returned an error status",
                    extra={
                        'status_code': ebay_response.status_code,
                        'body': (error_payload if isinstance(error_payload, str) else json.dumps(error_payload)[:500])
                    }
                )
                raise APIError(
                    status_code=400 if ebay_response.status_code < 500 else 502,
                    message=error_detail or 'eBay rejected the inventory creation request',
                    success=False
                )
            
            values = prepare_column_values(updated_record, DB_COLUMNS)
            
            try:
                with closing(get_db_conn()) as conn:
                    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                        cur.execute(
                            f"""
                            INSERT INTO ebay_ingestion ({', '.join(DB_COLUMNS)})
                            VALUES ({', '.join(['%s'] * len(DB_COLUMNS))})
                            RETURNING *
                            """,
                            values
                        )
                        record = cur.fetchone()
                        conn.commit()
            except psycopg2.Error as db_error:
                logger.error("Failed to insert inventory record", exc_info=True)
                raise APIError(
                    status_code=500,
                    message='Inventory item was created on eBay but failed to persist internally',
                    success=False
                ) from db_error
            
            data = dict(record) if record else {}
            success = True
            status_code = 201
        
        elif (http_method == 'GET' and (normalized_path == '/inventory/sync' or proxy_value == 'sync')):


            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)

            logger.info(f"Starting eBay inventory sync for user_id: {user_id}")
            
            fifteen_minutes_ago = datetime.now(timezone.utc) - timedelta(minutes=15)
            logger.info(f"Checking for jobs created after: {fifteen_minutes_ago}")
            
            with closing(get_db_conn()) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, created_at, status
                        FROM user_jobs
                        WHERE user_id = %s 
                          AND description = 'EBAY INVENTORY SYNC'
                          AND created_at >= %s
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        (user_id, fifteen_minutes_ago)
                    )
                    existing_job = cur.fetchone()
                    
                    if existing_job:
                        logger.warning(f"Found existing sync job (id: {existing_job['id']}) created at {existing_job['created_at']}")
                        raise APIError(
                            status_code=429,
                            message='A sync job was recently created. Please wait before starting a new sync.',
                            success=False
                        )
                    
                    logger.info(f"Creating new sync job for user_id: {user_id}")
                    cur.execute(
                        """
                        INSERT INTO user_jobs (user_id, status, description, created_at)
                        VALUES (%s, 'PENDING', 'EBAY INVENTORY SYNC', NOW())
                        RETURNING id
                        """,
                        (user_id,)
                    )
                    job_result = cur.fetchone()
                    sync_id = job_result['id']
                    conn.commit()
                    logger.info(f"Created new sync job with id: {sync_id}")
            
            payload = {
                'user_id': user_id,
                'sync_id': str(sync_id)
            }
            logger.info(f"Triggering Step Function with payload: {json.dumps(payload)}")
            
            try:
                response = stepfunctions.start_execution(
                    stateMachineArn='arn:aws:states:us-east-1:777666076796:stateMachine:InventorySync',
                    input=json.dumps(payload)
                )
                execution_arn = response.get('executionArn')
                logger.info(f"Step Function execution started: {execution_arn}")
            except ClientError as e:
                logger.error(f"Failed to start Step Function execution: {str(e)}")
                with closing(get_db_conn()) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE user_jobs
                            SET status = 'FAILED', updated_at = NOW()
                            WHERE id = %s
                            """,
                            (sync_id,)
                        )
                        conn.commit()
                raise APIError(
                    status_code=500,
                    message='Failed to start sync job. Please try again later.',
                    success=False
                )
            
            data = {
                "user_id": user_id,
                "sync_id": str(sync_id),
                "status": "PENDING"
            }
            
            success = True
            status_code = 200
        
        elif http_method == 'GET' and (
            (normalized_path.startswith('/inventory/') and normalized_path.count('/') >= 2)
            or proxy_value
        ):
            sku = extract_sku_from_path(normalized_path, proxy_value)
            if not sku or sku == 'sync':
                raise APIError(status_code=404, message='Inventory item not found', success=False)
            
            record = fetch_inventory_record(user_id, sku, active_only=True)
            
            if not record:
                raise APIError(status_code=404, message='Inventory item not found', success=False)
            
            data = dict(record)
            success = True
            status_code = 200
        
        elif http_method == 'PUT' and (
            (normalized_path.startswith('/inventory/') and normalized_path.endswith('/upload'))
            or (isinstance(proxy_value, str) and proxy_value.endswith('/upload'))
        ):
            
            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)
            
            base_path = normalized_path[:-len('/upload')] if normalized_path.endswith('/upload') else normalized_path
            proxy_for_sku = proxy_value[:-len('/upload')] if isinstance(proxy_value, str) and proxy_value.endswith('/upload') else proxy_value
            sku = extract_sku_from_path(base_path, proxy_for_sku)
            if not sku or sku == 'sync':
                raise APIError(status_code=400, message='SKU is required for uploads', success=False)
            
            filenames = extract_filenames_from_event(event)
            existing_record = fetch_inventory_record(user_id, sku, active_only=True)
            if not existing_record:
                raise APIError(status_code=404, message='Inventory item not found', success=False)
            
            inventory_id = existing_record.get('id') or sku
            upload_results = []
            master_urls: List[str] = []
            for filename in filenames:
                upload_id = str(uuid4())
                presigned_url = generate_presigned_upload_url(
                    user_id=user_id,
                    inventory_id=inventory_id,
                    upload_id=upload_id,
                    filename=filename,
                    action=UPLOAD_ACTION
                )
                destination_urls = build_destination_urls(user_id, upload_id)
                upload_results.append({
                    'filename': filename,
                    'upload_id': upload_id,
                    'action': UPLOAD_ACTION,
                    'destination_urls': destination_urls,
                    'presigned_url': presigned_url
                })
                master_urls.append(destination_urls['master'])
            
            updated_record = dict(existing_record)
            updated_record['product_image_urls'] = update_product_image_list(
                existing_record.get('product_image_urls'),
                master_urls
            )
            locale_info = normalize_locale(updated_record.get('locale'))
            updated_record['locale'] = locale_info['stored']
            
            ebay_payload = build_inventory_payload_from_record(updated_record)
            if not ebay_payload:
                raise APIError(
                    status_code=400,
                    message='Unable to build inventory payload for image update',
                    success=False
                )
            
            access_token = get_ebay_access_token(user_id)
            headers = {
                'Content-Language': locale_info['header'],
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'Authorization': f'Bearer {access_token}'
            }
            
            ebay_url = EBAY_CREATE_OR_REPLACE_URL.format(sku=sku)
            try:
                ebay_response = requests.put(
                    ebay_url,
                    headers=headers,
                    json=ebay_payload,
                    timeout=30
                )
            except requests.RequestException as e:
                logger.error(f"Network error when calling eBay inventory API for upload update: {str(e)}")
                raise APIError(
                    status_code=502,
                    message='Failed to reach eBay inventory service',
                    success=False
                )
            
            if ebay_response.status_code not in (200, 201, 204):
                error_detail = ''
                error_payload: Union[str, Dict[str, Any]] = ''
                try:
                    error_payload = ebay_response.json()
                    errors = error_payload.get('errors') if isinstance(error_payload, dict) else None
                    if errors:
                        error_detail = '; '.join(
                            filter(
                                None,
                                [err.get('longMessage') or err.get('message') for err in errors]
                            )
                        )
                except ValueError:
                    error_payload = ebay_response.text
                logger.error(
                    "eBay API returned an error status during upload update",
                    extra={
                        'status_code': ebay_response.status_code,
                        'body': (error_payload if isinstance(error_payload, str) else json.dumps(error_payload)[:500])
                    }
                )
                raise APIError(
                    status_code=400 if ebay_response.status_code < 500 else 502,
                    message=error_detail or 'eBay rejected the inventory image update request',
                    success=False
                )
            
            update_values = prepare_column_values(updated_record, UPDATE_COLUMNS)
            update_values.extend([updated_record['id'], user_id])
            
            try:
                with closing(get_db_conn()) as conn:
                    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                        cur.execute(
                            f"""
                            UPDATE ebay_ingestion
                            SET {', '.join(f"{column} = %s" for column in UPDATE_COLUMNS)}, updated_at = NOW()
                            WHERE id = %s AND user_id = %s
                            RETURNING *
                            """,
                            update_values
                        )
                        cur.fetchone()
                        conn.commit()
            except psycopg2.Error as db_error:
                logger.error("Failed to update inventory record with new image URLs", exc_info=True)
                raise APIError(
                    status_code=500,
                    message='Inventory images were updated on eBay but failed to persist internally',
                    success=False
                ) from db_error
            
            data = {sku: upload_results}
            success = True
            status_code = 200
        
        elif http_method == 'POST' and (
            (normalized_path.startswith('/inventory/') and normalized_path.count('/') >= 2)
            or proxy_value
        ):
            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)

            sku = extract_sku_from_path(normalized_path, proxy_value)
            if sku == 'sync':
                raise APIError(status_code=400, message='SKU is required', success=False)
            if not sku:
                raise APIError(status_code=400, message='SKU is required', success=False)
            
            body = parse_json_body(
                event,
                require_non_empty=True,
                empty_error='No fields provided for update'
            )
            
            existing_record = fetch_inventory_record(user_id, sku, active_only=True)
            
            if not existing_record:
                raise APIError(status_code=404, message='Inventory item not found', success=False)
            
            updated_record, has_changes = apply_inventory_updates(dict(existing_record), body)
            if not has_changes:
                raise APIError(status_code=400, message='No valid fields supplied for update', success=False)
            
            locale_info = normalize_locale(updated_record.get('locale'))
            updated_record['locale'] = locale_info['stored']
            
            ebay_payload = build_inventory_payload_from_record(updated_record)
            if not ebay_payload:
                raise APIError(
                    status_code=400,
                    message='Unable to build inventory payload for eBay update',
                    success=False
                )
            
            access_token = get_ebay_access_token(user_id)
            headers = {
                'Content-Language': locale_info['header'],
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'Authorization': f'Bearer {access_token}'
            }
            
            ebay_url = EBAY_CREATE_OR_REPLACE_URL.format(sku=sku)
            try:
                ebay_response = requests.put(
                    ebay_url,
                    headers=headers,
                    json=ebay_payload,
                    timeout=30
                )
            except requests.RequestException as e:
                logger.error(f"Network error when calling eBay inventory API: {str(e)}")
                raise APIError(
                    status_code=502,
                    message='Failed to reach eBay inventory service',
                    success=False
                )
            
            logger.info(f"eBay API responded with status {ebay_response.status_code} for SKU {sku}")
            if ebay_response.status_code not in (200, 201, 204):
                error_detail = ''
                try:
                    error_payload = ebay_response.json()
                    errors = error_payload.get('errors') if isinstance(error_payload, dict) else None
                    if errors:
                        error_detail = '; '.join(
                            filter(
                                None,
                                [err.get('longMessage') or err.get('message') for err in errors]
                            )
                        )
                except ValueError:
                    error_payload = ebay_response.text
                logger.error(
                    "eBay API returned an error status during update",
                    extra={
                        'status_code': ebay_response.status_code,
                        'body': (error_payload if isinstance(error_payload, str) else json.dumps(error_payload)[:500])
                    }
                )
                raise APIError(
                    status_code=400 if ebay_response.status_code < 500 else 502,
                    message=error_detail or 'eBay rejected the inventory update request',
                    success=False
                )
            
            update_values = prepare_column_values(updated_record, UPDATE_COLUMNS)
            update_values.extend([updated_record['id'], user_id])
            
            try:
                with closing(get_db_conn()) as conn:
                    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                        cur.execute(
                            f"""
                            UPDATE ebay_ingestion
                            SET {', '.join(f"{column} = %s" for column in UPDATE_COLUMNS)}, updated_at = NOW()
                            WHERE id = %s AND user_id = %s
                            RETURNING *
                            """,
                            update_values
                        )
                        record = cur.fetchone()
                        conn.commit()
            except psycopg2.Error as db_error:
                logger.error("Failed to update inventory record", exc_info=True)
                raise APIError(
                    status_code=500,
                    message='Inventory item was updated on eBay but failed to persist internally',
                    success=False
                ) from db_error
            
            data = dict(record) if record else {}
            success = True
            status_code = 200
        
        elif http_method == 'DELETE' and (
            (normalized_path.startswith('/inventory/') and normalized_path.count('/') >= 2)
            or proxy_value
        ):
            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)

            sku = extract_sku_from_path(normalized_path, proxy_value)
            if sku == 'sync':
                raise APIError(status_code=400, message='SKU is required', success=False)
            if not sku:
                raise APIError(status_code=400, message='SKU is required', success=False)
            
            existing_record = fetch_inventory_record(user_id, sku, active_only=True)
            
            if not existing_record:
                raise APIError(status_code=404, message='Inventory item not found', success=False)
            
            access_token = get_ebay_access_token(user_id)
            headers = {
                'Authorization': f'Bearer {access_token}'
            }
            
            ebay_url = EBAY_CREATE_OR_REPLACE_URL.format(sku=sku)
            try:
                ebay_response = requests.delete(
                    ebay_url,
                    headers=headers,
                    timeout=30
                )
            except requests.RequestException as e:
                logger.error(f"Network error when calling eBay inventory delete API: {str(e)}")
                raise APIError(
                    status_code=502,
                    message='Failed to reach eBay inventory service',
                    success=False
                )
            
            if ebay_response.status_code not in (200, 204):
                logger.error(
                    "eBay API returned an error status during delete",
                    extra={
                        'status_code': ebay_response.status_code,
                        'body': ebay_response.text[:500]
                    }
                )
                raise APIError(
                    status_code=400 if ebay_response.status_code < 500 else 502,
                    message='eBay rejected the inventory delete request',
                    success=False
                )
            
            try:
                with closing(get_db_conn()) as conn:
                    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                        cur.execute(
                            """
                            UPDATE ebay_ingestion
                            SET active = false, updated_at = NOW()
                            WHERE user_id = %s AND sku = %s
                            RETURNING *
                            """,
                            (user_id, sku)
                        )
                        record = cur.fetchone()
                        conn.commit()
            except psycopg2.Error as db_error:
                logger.error("Failed to mark inventory record inactive", exc_info=True)
                raise APIError(
                    status_code=500,
                    message='Inventory item was deleted on eBay but failed to persist internally',
                    success=False
                ) from db_error
            
            data = dict(record) if record else {'sku': sku, 'active': False}
            success = True
            status_code = 200
        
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
