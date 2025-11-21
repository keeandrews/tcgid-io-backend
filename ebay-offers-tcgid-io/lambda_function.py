import json
import logging
from os import environ
from typing import Dict, Any, Union, Tuple, List, Optional
from contextlib import closing
from uuid import UUID
from boto3.session import Session
from botocore.exceptions import BotoCoreError, ClientError
from datetime import datetime, timezone
from urllib.parse import urlencode
import requests
import psycopg2
import psycopg2.extras

logger = logging.getLogger()
logger.setLevel(logging.INFO)

session = Session()
secrets_manager = session.client(service_name='secretsmanager', region_name=environ.get('APP_REGION'))
lambda_client = session.client(service_name='lambda', region_name=environ.get('APP_REGION'))

EBAY_CREATE_OFFER_URL = 'https://api.ebay.com/sell/inventory/v1/offer'
EBAY_OFFER_URL = 'https://api.ebay.com/sell/inventory/v1/offer/{offer_id}'

DEFAULT_CONTENT_LANGUAGE = 'en-US'
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200

REGULATORY_INFO_EBAY_KEY = 'ebay_offer_id'

OFFER_JSONB_COLUMNS = {'pricing_summary', 'tax_info', 'regulatory_info'}

OFFER_INSERT_COLUMNS = [
    'sku',
    'marketplace_id',
    'format',
    'category_id',
    'merchant_location_key',
    'listing_duration',
    'listing_start_date',
    'include_catalog_product_details',
    'listing_description',
    'payment_policy_id',
    'fulfillment_policy_id',
    'return_policy_id',
    'pricing_summary',
    'quantity_limit_per_buyer',
    'available_quantity',
    'store_category_id',
    'store_category2_id',
    'best_offer_enabled',
    'hide_buyer_details',
    'tax_info',
    'regulatory_info',
    'active'
]

OFFER_UPDATE_COLUMNS = [column for column in OFFER_INSERT_COLUMNS if column != 'sku']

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

def get_ebay_access_token(user_id: str) -> str:
    """
    Invokes the ebay-oauth-tcgid-io Lambda to retrieve a valid eBay access token.
    """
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

secrets = APISecrets()

def parse_json_body(event, *, require_non_empty: bool = False, empty_error: str = 'Request body cannot be empty') -> Dict[str, Any]:
    raw_body = event.get('body')
    if raw_body is None:
        raise APIError(status_code=400, message='Request body is required', success=False)
    if isinstance(raw_body, str) and not raw_body.strip():
        if require_non_empty:
            raise APIError(status_code=400, message=empty_error, success=False)
        return {}
    try:
        body = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise APIError(status_code=400, message='Invalid JSON payload', success=False) from exc
    if not isinstance(body, dict):
        raise APIError(status_code=400, message='Request body must be a JSON object', success=False)
    if require_non_empty and not body:
        raise APIError(status_code=400, message=empty_error, success=False)
    return body

def normalize_uuid_str(value: Any, field_name: str) -> str:
    if not value or not isinstance(value, str):
        raise APIError(status_code=400, message=f'{field_name} is required', success=False)
    try:
        return str(UUID(value))
    except (ValueError, TypeError) as exc:
        raise APIError(status_code=400, message=f'{field_name} must be a valid UUID string', success=False) from exc

def extract_content_language(payload: Dict[str, Any]) -> str:
    return (
        payload.get('contentLanguage')
        or payload.get('content_language')
        or DEFAULT_CONTENT_LANGUAGE
    )

def build_ebay_offer_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    excluded = {'contentLanguage', 'content_language'}
    return {key: value for key, value in payload.items() if key not in excluded}

def parse_iso_datetime_value(value: Any, field_name: str) -> Optional[datetime]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise APIError(status_code=400, message=f'{field_name} must be an ISO-8601 string', success=False)
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith('Z'):
        cleaned = cleaned[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise APIError(status_code=400, message=f'{field_name} must follow ISO-8601 format', success=False) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed

def convert_store_category_names(store_category_names: Any) -> Tuple[Optional[str], Optional[str]]:
    if store_category_names is None:
        return None, None
    if not isinstance(store_category_names, list):
        raise APIError(status_code=400, message='storeCategoryNames must be an array of strings', success=False)
    sanitized = [value.strip() for value in store_category_names if isinstance(value, str) and value.strip()]
    if not sanitized:
        return None, None
    first = sanitized[0]
    second = sanitized[1] if len(sanitized) > 1 else None
    return first, second

def ensure_user_inventory(user_id: str, sku: str) -> str:
    normalized_sku = normalize_uuid_str(sku, 'sku')
    with closing(get_db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM ebay_ingestion
                WHERE id = %s AND user_id = %s AND active = true
                LIMIT 1
                """,
                (normalized_sku, user_id)
            )
            exists = cur.fetchone()
            if not exists:
                raise APIError(
                    status_code=404,
                    message='Inventory item not found for user or inactive',
                    success=False
                )
    return normalized_sku

def ensure_offer_uniqueness(
    user_id: str,
    sku: str,
    marketplace_id: str,
    offer_format: str,
    *,
    exclude_offer_id: Optional[str] = None
) -> None:
    query = [
        """
        SELECT eo.id
        FROM ebay_offers eo
        JOIN ebay_ingestion ei ON eo.sku = ei.id
        WHERE ei.user_id = %s
          AND eo.sku = %s
          AND eo.marketplace_id = %s
          AND eo.format = %s
        """
    ]
    params: List[Any] = [user_id, sku, marketplace_id, offer_format]
    if exclude_offer_id:
        query.append("AND eo.id <> %s")
        params.append(exclude_offer_id)
    query.append("LIMIT 1")
    with closing(get_db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute(' '.join(query), tuple(params))
            if cur.fetchone():
                raise APIError(
                    status_code=409,
                    message='An offer with this sku/marketplace/format already exists',
                    success=False
                )

def list_user_offers(user_id: str, limit: int, offset: int, active_only: bool = True) -> Tuple[List[Dict[str, Any]], int]:
    filters = ["ei.user_id = %s"]
    params: List[Any] = [user_id]
    if active_only:
        filters.append("eo.active = true")
    where_clause = ' AND '.join(filters)
    with closing(get_db_conn()) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT COUNT(*) AS total
                FROM ebay_offers eo
                JOIN ebay_ingestion ei ON eo.sku = ei.id
                WHERE {where_clause}
                """,
                params
            )
            total_result = cur.fetchone()
            total = total_result['total'] if total_result else 0

            cur.execute(
                f"""
                SELECT eo.*, ei.product_image_urls, ei.product_title
                FROM ebay_offers eo
                JOIN ebay_ingestion ei ON eo.sku = ei.id
                WHERE {where_clause}
                ORDER BY eo.created_at DESC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset]
            )
            rows = cur.fetchall()
            return [dict(row) for row in rows], total

def fetch_offer_record(user_id: str, offer_id: str) -> Dict[str, Any]:
    with closing(get_db_conn()) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT eo.*, ei.product_image_urls, ei.product_title
                FROM ebay_offers eo
                JOIN ebay_ingestion ei ON eo.sku = ei.id
                WHERE eo.id = %s AND ei.user_id = %s
                LIMIT 1
                """,
                (offer_id, user_id)
            )
            row = cur.fetchone()
            if not row:
                raise APIError(status_code=404, message='Offer not found', success=False)
            return dict(row)

def delete_offer_record(user_id: str, offer_id: str) -> Dict[str, Any]:
    with closing(get_db_conn()) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                DELETE FROM ebay_offers eo
                USING ebay_ingestion ei
                WHERE eo.id = %s
                  AND eo.sku = ei.id
                  AND ei.user_id = %s
                RETURNING eo.*
                """,
                (offer_id, user_id)
            )
            row = cur.fetchone()
            if not row:
                raise APIError(status_code=404, message='Offer not found or already deleted', success=False)
            conn.commit()
            return dict(row)

def prepare_offer_column_values(record: Dict[str, Any], columns: List[str]) -> List[Any]:
    values: List[Any] = []
    for column in columns:
        value = record.get(column)
        if column in OFFER_JSONB_COLUMNS and value is not None:
            value = psycopg2.extras.Json(value)
        values.append(value)
    return values

def insert_offer_record(record: Dict[str, Any]) -> Dict[str, Any]:
    values = prepare_offer_column_values(record, OFFER_INSERT_COLUMNS)
    placeholders = ', '.join(['%s'] * len(OFFER_INSERT_COLUMNS))
    columns_sql = ', '.join(OFFER_INSERT_COLUMNS)
    with closing(get_db_conn()) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"""
                INSERT INTO ebay_offers ({columns_sql})
                VALUES ({placeholders})
                RETURNING *
                """,
                values
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                raise APIError(status_code=500, message='Failed to persist offer', success=False)
            return dict(row)

def update_offer_record_db(user_id: str, offer_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    set_clauses: List[str] = []
    values: List[Any] = []
    for column in OFFER_UPDATE_COLUMNS:
        if column in updates:
            value = updates[column]
            if column in OFFER_JSONB_COLUMNS and value is not None:
                value = psycopg2.extras.Json(value)
            set_clauses.append(f"{column} = %s")
            values.append(value)
    if not set_clauses:
        return fetch_offer_record(user_id, offer_id)
    set_sql = ', '.join(set_clauses)
    with closing(get_db_conn()) as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                f"""
                UPDATE ebay_offers
                SET {set_sql}
                WHERE id = %s
                RETURNING *
                """,
                values + [offer_id]
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                raise APIError(status_code=404, message='Offer not found', success=False)
            return dict(row)

def merge_regulatory_info(
    existing_regulatory: Any,
    regulatory_payload: Any,
    listing_policies: Any,
    ebay_offer_id: Optional[str]
) -> Dict[str, Any]:
    merged: Dict[str, Any] = {}
    if isinstance(existing_regulatory, dict):
        merged.update(existing_regulatory)
    elif isinstance(existing_regulatory, str):
        try:
            parsed = json.loads(existing_regulatory)
            if isinstance(parsed, dict):
                merged.update(parsed)
        except json.JSONDecodeError:
            pass
    if regulatory_payload is not None:
        if not isinstance(regulatory_payload, dict):
            raise APIError(status_code=400, message='regulatory must be an object', success=False)
        merged['regulatory'] = regulatory_payload
    if listing_policies is not None:
        if not isinstance(listing_policies, dict):
            raise APIError(status_code=400, message='listingPolicies must be an object', success=False)
        merged['listingPolicies'] = listing_policies
    if ebay_offer_id:
        merged[REGULATORY_INFO_EBAY_KEY] = ebay_offer_id
    return merged

def build_offer_record_from_payload(
    payload: Dict[str, Any],
    *,
    normalized_sku: str,
    existing: Optional[Dict[str, Any]] = None,
    ebay_offer_id: Optional[str] = None
) -> Dict[str, Any]:
    record: Dict[str, Any] = dict(existing) if existing else {}
    record['sku'] = normalized_sku

    marketplace_id = payload.get('marketplaceId')
    if marketplace_id is not None:
        if not isinstance(marketplace_id, str):
            raise APIError(status_code=400, message='marketplaceId must be a string', success=False)
        record['marketplace_id'] = marketplace_id.upper()

    offer_format = payload.get('format')
    if offer_format is not None:
        if not isinstance(offer_format, str):
            raise APIError(status_code=400, message='format must be a string', success=False)
        record['format'] = offer_format.upper()

    category_id = payload.get('categoryId')
    if category_id is not None:
        if not isinstance(category_id, str):
            raise APIError(status_code=400, message='categoryId must be a string', success=False)
        record['category_id'] = category_id

    merchant_location_key = payload.get('merchantLocationKey')
    if merchant_location_key is not None:
        if not isinstance(merchant_location_key, str):
            raise APIError(status_code=400, message='merchantLocationKey must be a string', success=False)
        record['merchant_location_key'] = merchant_location_key

    listing_duration = payload.get('listingDuration')
    if listing_duration is not None:
        if not isinstance(listing_duration, str):
            raise APIError(status_code=400, message='listingDuration must be a string', success=False)
        record['listing_duration'] = listing_duration.upper()

    listing_start_date = payload.get('listingStartDate')
    if listing_start_date is not None:
        record['listing_start_date'] = parse_iso_datetime_value(listing_start_date, 'listingStartDate')

    include_catalog = payload.get('includeCatalogProductDetails')
    if include_catalog is not None:
        record['include_catalog_product_details'] = bool(include_catalog)
    elif 'include_catalog_product_details' not in record:
        record['include_catalog_product_details'] = True

    listing_description = payload.get('listingDescription')
    if listing_description is not None:
        if not isinstance(listing_description, str):
            raise APIError(status_code=400, message='listingDescription must be a string', success=False)
        record['listing_description'] = listing_description

    pricing_summary = payload.get('pricingSummary')
    if pricing_summary is not None:
        if not isinstance(pricing_summary, dict):
            raise APIError(status_code=400, message='pricingSummary must be an object', success=False)
        record['pricing_summary'] = pricing_summary

    quantity_limit = payload.get('quantityLimitPerBuyer')
    if quantity_limit is not None:
        try:
            record['quantity_limit_per_buyer'] = int(quantity_limit)
        except (TypeError, ValueError) as exc:
            raise APIError(status_code=400, message='quantityLimitPerBuyer must be an integer', success=False) from exc

    available_quantity = payload.get('availableQuantity')
    if available_quantity is not None:
        try:
            record['available_quantity'] = int(available_quantity)
        except (TypeError, ValueError) as exc:
            raise APIError(status_code=400, message='availableQuantity must be an integer', success=False) from exc

    store_category_names = payload.get('storeCategoryNames')
    if store_category_names is not None:
        first_category, second_category = convert_store_category_names(store_category_names)
        record['store_category_id'] = first_category
        record['store_category2_id'] = second_category

    hide_buyer_details = payload.get('hideBuyerDetails')
    if hide_buyer_details is not None:
        record['hide_buyer_details'] = bool(hide_buyer_details)

    listing_policies = payload.get('listingPolicies')
    tax_payload = payload.get('tax')
    regulatory_payload = payload.get('regulatory')

    if tax_payload is not None:
        if not isinstance(tax_payload, dict):
            raise APIError(status_code=400, message='tax must be an object', success=False)
        record['tax_info'] = tax_payload

    if listing_policies is not None:
        if not isinstance(listing_policies, dict):
            raise APIError(status_code=400, message='listingPolicies must be an object', success=False)
        payment_policy_id = listing_policies.get('paymentPolicyId')
        if payment_policy_id is not None:
            record['payment_policy_id'] = payment_policy_id
        fulfillment_policy_id = listing_policies.get('fulfillmentPolicyId')
        if fulfillment_policy_id is not None:
            record['fulfillment_policy_id'] = fulfillment_policy_id
        return_policy_id = listing_policies.get('returnPolicyId')
        if return_policy_id is not None:
            record['return_policy_id'] = return_policy_id
        best_offer_terms = listing_policies.get('bestOfferTerms')
        if isinstance(best_offer_terms, dict) and 'bestOfferEnabled' in best_offer_terms:
            record['best_offer_enabled'] = bool(best_offer_terms.get('bestOfferEnabled'))

    existing_reg_info = record.get('regulatory_info')
    merged_regulatory = merge_regulatory_info(existing_reg_info, regulatory_payload, listing_policies, ebay_offer_id)
    record['regulatory_info'] = merged_regulatory

    record['active'] = record.get('active', True)
    return record

def extract_ebay_offer_id(record: Dict[str, Any]) -> Optional[str]:
    reg_info = record.get('regulatory_info')
    parsed = None
    if isinstance(reg_info, dict):
        parsed = reg_info
    elif isinstance(reg_info, str):
        try:
            loaded = json.loads(reg_info)
            if isinstance(loaded, dict):
                parsed = loaded
        except json.JSONDecodeError:
            parsed = None
    if not isinstance(parsed, dict):
        return None
    return (
        parsed.get(REGULATORY_INFO_EBAY_KEY)
        or parsed.get('offerId')
        or parsed.get('offer_id')
    )

def parse_limit_offset(query_params: Optional[Dict[str, Any]]) -> Tuple[int, int]:
    params = query_params or {}
    try:
        limit = int(params.get('limit', DEFAULT_LIST_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_LIST_LIMIT
    try:
        offset = int(params.get('offset', 0))
    except (TypeError, ValueError):
        offset = 0
    limit = max(1, min(limit, MAX_LIST_LIMIT))
    offset = max(0, offset)
    return limit, offset

def extract_offer_id_from_path(normalized_path: str, proxy_value: Optional[str]) -> str:
    if proxy_value:
        return proxy_value.split('/')[0]
    segments = normalized_path.split('/')
    return segments[2] if len(segments) > 2 else ''

def extract_error_messages(payload: Any) -> str:
    if isinstance(payload, dict):
        errors = payload.get('errors')
        if isinstance(errors, list):
            messages = [
                err.get('longMessage') or err.get('message')
                for err in errors
                if isinstance(err, dict)
            ]
            messages = [msg for msg in messages if msg]
            if messages:
                return '; '.join(messages)
        warnings = payload.get('warnings')
        if isinstance(warnings, list):
            messages = [
                warn.get('longMessage') or warn.get('message')
                for warn in warnings
                if isinstance(warn, dict)
            ]
            messages = [msg for msg in messages if msg]
            if messages:
                return '; '.join(messages)
    return ''

def call_ebay_create_offer(user_id: str, content_language: str, offer_payload: Dict[str, Any]) -> Dict[str, Any]:
    access_token = get_ebay_access_token(user_id)
    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json',
        'Content-Language': content_language,
        'Accept': 'application/json'
    }
    try:
        response = requests.post(
            EBAY_CREATE_OFFER_URL,
            headers=headers,
            json=offer_payload,
            timeout=30
        )
    except requests.RequestException as exc:
        logger.error("Network error when calling eBay createOffer", exc_info=True)
        raise APIError(status_code=502, message='Failed to reach eBay offer service', success=False) from exc

    if response.status_code != 201:
        logger.error(
            "eBay createOffer failed",
            extra={'status_code': response.status_code, 'body': response.text[:500]}
        )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        message = extract_error_messages(payload) or 'eBay rejected the offer creation request'
        raise APIError(
            status_code=400 if response.status_code < 500 else 502,
            message=message,
            success=False
        )

    try:
        payload = response.json()
    except ValueError as exc:
        logger.error("Invalid JSON from eBay createOffer", exc_info=True)
        raise APIError(status_code=502, message='Invalid response from eBay offer service', success=False) from exc

    if not isinstance(payload, dict):
        raise APIError(status_code=502, message='Unexpected response from eBay offer service', success=False)
    return payload

def call_ebay_update_offer(user_id: str, content_language: str, ebay_offer_id: str, offer_payload: Dict[str, Any]) -> Dict[str, Any]:
    access_token = get_ebay_access_token(user_id)
    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json',
        'Content-Language': content_language,
        'Accept': 'application/json'
    }
    url = EBAY_OFFER_URL.format(offer_id=ebay_offer_id)
    try:
        response = requests.put(url, headers=headers, json=offer_payload, timeout=30)
    except requests.RequestException as exc:
        logger.error("Network error when calling eBay updateOffer", exc_info=True)
        raise APIError(status_code=502, message='Failed to reach eBay offer service', success=False) from exc

    if response.status_code not in (200, 204):
        logger.error(
            "eBay updateOffer failed",
            extra={'status_code': response.status_code, 'body': response.text[:500]}
        )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        message = extract_error_messages(payload) or 'eBay rejected the offer update request'
        raise APIError(
            status_code=400 if response.status_code < 500 else 502,
            message=message,
            success=False
        )

    if response.status_code == 204:
        return {}
    try:
        return response.json()
    except ValueError:
        return {}

def call_ebay_delete_offer(user_id: str, ebay_offer_id: str) -> None:
    access_token = get_ebay_access_token(user_id)
    headers = {
        'Authorization': f'Bearer {access_token}',
        'Accept': 'application/json'
    }
    url = EBAY_OFFER_URL.format(offer_id=ebay_offer_id)
    try:
        response = requests.delete(url, headers=headers, timeout=30)
    except requests.RequestException as exc:
        logger.error("Network error when calling eBay deleteOffer", exc_info=True)
        raise APIError(status_code=502, message='Failed to reach eBay offer service', success=False) from exc

    if response.status_code not in (200, 202, 204, 404):
        logger.error(
            "eBay deleteOffer failed",
            extra={'status_code': response.status_code, 'body': response.text[:500]}
        )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        message = extract_error_messages(payload) or 'eBay rejected the offer delete request'
        raise APIError(
            status_code=400 if response.status_code < 500 else 502,
            message=message,
            success=False
        )
    if response.status_code == 404:
        logger.warning("eBay deleteOffer reported missing offer", extra={'offer_id': ebay_offer_id})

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

        query_params = event.get('queryStringParameters') or {}
        include_inactive_param = query_params.get('includeInactive') or query_params.get('include_inactive')
        include_inactive = isinstance(include_inactive_param, str) and include_inactive_param.lower() in {'1', 'true', 'yes'}

        if normalized_path == '/offers' and http_method == 'GET':
            limit, offset = parse_limit_offset(query_params)
            logger.info(f"Listing offers for user {user_id} with limit={limit}, offset={offset}, include_inactive={include_inactive}")
            records, total = list_user_offers(user_id, limit, offset, active_only=not include_inactive)

            def build_link(offset_value: int) -> str:
                params = {'limit': limit, 'offset': offset_value}
                if include_inactive:
                    params['includeInactive'] = 'true'
                return f"/offers?{urlencode(params)}"

            previous = build_link(max(0, offset - limit)) if offset > 0 else None
            next_offset = offset + limit
            next_link = build_link(next_offset) if next_offset < total else None

            data = {
                'metadata': {
                    'limit': limit,
                    'offset': offset,
                    'returned': len(records),
                    'total': total,
                    'includeInactive': include_inactive,
                    'previous': previous,
                    'next': next_link
                },
                'records': records
            }
            success = True
            status_code = 200

        elif normalized_path == '/offers' and http_method == 'POST':
            user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
            if user_type == "demo":
                raise APIError(status_code=403, message='This API is not available to demo users', success=False)

            body = parse_json_body(event, require_non_empty=True, empty_error='Offer payload cannot be empty')
            required_fields = ['sku', 'marketplaceId', 'format']
            missing_fields = [field for field in required_fields if not body.get(field)]
            if missing_fields:
                raise APIError(
                    status_code=400,
                    message=f"Missing required fields: {', '.join(missing_fields)}",
                    success=False
                )

            normalized_sku = ensure_user_inventory(user_id, str(body['sku']))
            marketplace_value = body.get('marketplaceId')
            offer_format = body.get('format')
            if not isinstance(marketplace_value, str):
                raise APIError(status_code=400, message='marketplaceId must be a string', success=False)
            if not isinstance(offer_format, str):
                raise APIError(status_code=400, message='format must be a string', success=False)

            normalized_marketplace = marketplace_value.upper()
            normalized_format = offer_format.upper()
            ensure_offer_uniqueness(user_id, normalized_sku, normalized_marketplace, normalized_format)

            content_language = extract_content_language(body)
            ebay_payload = build_ebay_offer_payload(body)
            ebay_response = call_ebay_create_offer(user_id, content_language, ebay_payload)
            ebay_offer_id = ebay_response.get('offerId')
            if not ebay_offer_id:
                raise APIError(status_code=502, message='eBay did not return an offerId', success=False)

            record_payload = build_offer_record_from_payload(
                body,
                normalized_sku=normalized_sku,
                ebay_offer_id=ebay_offer_id
            )
            record_payload['marketplace_id'] = normalized_marketplace
            record_payload['format'] = normalized_format

            inserted_record = insert_offer_record(record_payload)
            data = {
                'record': inserted_record,
                'ebay': ebay_response
            }
            success = True
            status_code = 201

        elif (
            (normalized_path.startswith('/offers/') and normalized_path.count('/') >= 2)
            or proxy_value
        ):
            offer_id_raw = extract_offer_id_from_path(normalized_path, proxy_value)
            if not offer_id_raw:
                raise APIError(status_code=404, message='Offer not found', success=False)
            normalized_offer_id = normalize_uuid_str(offer_id_raw, 'offer_id')

            if http_method == 'GET':
                record = fetch_offer_record(user_id, normalized_offer_id)
                data = record
                success = True
                status_code = 200

            elif http_method in {'POST', 'PUT'}:
                user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
                if user_type == "demo":
                    raise APIError(status_code=403, message='This API is not available to demo users', success=False)

                body = parse_json_body(event, require_non_empty=True, empty_error='Offer payload cannot be empty')
                record = fetch_offer_record(user_id, normalized_offer_id)
                existing_sku = str(record['sku'])

                if 'sku' in body:
                    if normalize_uuid_str(str(body['sku']), 'sku') != existing_sku:
                        raise APIError(status_code=400, message='sku cannot be changed for an existing offer', success=False)

                new_marketplace = record.get('marketplace_id')
                if 'marketplaceId' in body:
                    if not isinstance(body['marketplaceId'], str):
                        raise APIError(status_code=400, message='marketplaceId must be a string', success=False)
                    new_marketplace = body['marketplaceId'].upper()

                new_format = record.get('format')
                if 'format' in body:
                    if not isinstance(body['format'], str):
                        raise APIError(status_code=400, message='format must be a string', success=False)
                    new_format = body['format'].upper()

                if not new_marketplace or not new_format:
                    raise APIError(status_code=400, message='Existing offer is missing marketplace/format metadata', success=False)

                ensure_offer_uniqueness(
                    user_id,
                    existing_sku,
                    new_marketplace,
                    new_format,
                    exclude_offer_id=normalized_offer_id
                )

                ebay_offer_id = extract_ebay_offer_id(record)
                if not ebay_offer_id:
                    raise APIError(
                        status_code=400,
                        message='Offer is missing eBay metadata and cannot be updated. Recreate the offer.',
                        success=False
                    )

                content_language = extract_content_language(body)
                ebay_payload = build_ebay_offer_payload(body)
                ebay_response = call_ebay_update_offer(user_id, content_language, ebay_offer_id, ebay_payload)

                updated_payload = build_offer_record_from_payload(
                    body,
                    normalized_sku=existing_sku,
                    existing=record,
                    ebay_offer_id=ebay_offer_id
                )
                updated_payload['marketplace_id'] = new_marketplace
                updated_payload['format'] = new_format

                updated_record = update_offer_record_db(user_id, normalized_offer_id, updated_payload)
                data = {
                    'record': updated_record,
                    'ebay': ebay_response
                }
                success = True
                status_code = 200

            elif http_method == 'DELETE':
                user_type = event.get("requestContext",{}).get("authorizer",{}).get("claims",{}).get("custom:user-type", "demo")
                if user_type == "demo":
                    raise APIError(status_code=403, message='This API is not available to demo users', success=False)

                record = fetch_offer_record(user_id, normalized_offer_id)
                ebay_offer_id = extract_ebay_offer_id(record)
                if not ebay_offer_id:
                    raise APIError(
                        status_code=400,
                        message='Offer is missing eBay metadata and cannot be deleted. Recreate the offer.',
                        success=False
                    )
                call_ebay_delete_offer(user_id, ebay_offer_id)
                delete_offer_record(user_id, normalized_offer_id)
                data = {
                    'deleted': True,
                    'offer_id': normalized_offer_id,
                    'ebay_offer_id': ebay_offer_id
                }
                success = True
                status_code = 200

            else:
                raise APIError(status_code=405, message='Method not allowed for this route', success=False)

        else:
            raise APIError(status_code=404, message='Route not found', success=False)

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
