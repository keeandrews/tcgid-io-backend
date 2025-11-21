import json
import logging
from os import environ

from boto3.session import Session
import psycopg2
from psycopg2.extras import Json
from botocore.exceptions import ClientError
import requests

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
    """
    event:
    {
      "user_id": "string",
      "access_token": "string",
      "access_token_expiry": int,
      "path": "string",
      "total_processed": int
    }
    """

    user_id = event["user_id"]
    sync_id = event["sync_id"]
    access_token = event["access_token"]
    access_token_expiry = event.get("access_token_expiry")
    path = event["path"]
    total_processed = event.get("total_processed", 0)

    url = secrets.EBAY_BASE_URL + path

    logger.info(f"Fetching eBay inventory page for user={user_id}, url={url}")

    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }

    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    total = data.get("total", 0)
    size = data.get("size", 0)
    items = data.get("inventoryItems", []) or []
    next_path = data.get("next")

    logger.info(
        f"Response: total={total}, size={size}, items_in_page={len(items)}, next={next_path}"
    )

    if total == 0 and size == 0:
        logger.info("No inventory items returned. Marking as done.")
        done = True

    else:

        if items:
            insert_inventory_items_into_db(user_id, sync_id, items)
            total_processed += len(items)
            logger.info(
                f"Upserted {len(items)} items for user={user_id}, total_processed={total_processed}"
            )

        done = not bool(next_path)

    new_state = {
        "user_id": user_id,
        "sync_id": sync_id,
        "access_token": access_token,
        "access_token_expiry": access_token_expiry,
        "path": next_path if not done else None,
        "total_processed": total_processed,
        "done": done,
    }

    return new_state

def insert_inventory_items_into_db(user_id: str, sync_id: str, items: list):
    """
    Upsert this page of inventory items into the eBay ingestion table.

    - INSERT a row for (user_id, sku) if it doesn't exist.
    - UPDATE the existing row if it does.
    """

    sql = f"""
    INSERT INTO {secrets.EBAY_INGEST_TABLE} (
        user_id,
        sku,
        sync_id,
        condition,
        condition_description,
        locale,
        group_ids,
        inventory_item_group_keys,
        availability,
        condition_descriptors,
        package_weight_and_size,
        product_aspects,
        product_brand,
        product_description,
        product_ean,
        product_epid,
        product_image_urls,
        product_isbn,
        product_mpn,
        product_subtitle,
        product_title,
        product_upc,
        product_video_ids,
        active
    )
    VALUES (
        %(user_id)s,
        %(sku)s,
        %(sync_id)s,
        %(condition)s,
        %(condition_description)s,
        %(locale)s,
        %(group_ids)s,
        %(inventory_item_group_keys)s,
        %(availability)s,
        %(condition_descriptors)s,
        %(package_weight_and_size)s,
        %(product_aspects)s,
        %(product_brand)s,
        %(product_description)s,
        %(product_ean)s,
        %(product_epid)s,
        %(product_image_urls)s,
        %(product_isbn)s,
        %(product_mpn)s,
        %(product_subtitle)s,
        %(product_title)s,
        %(product_upc)s,
        %(product_video_ids)s,
        TRUE
    )
    ON CONFLICT (user_id, sku) DO UPDATE
    SET
        sync_id                 = EXCLUDED.sync_id,
        condition               = EXCLUDED.condition,
        condition_description   = EXCLUDED.condition_description,
        locale                  = EXCLUDED.locale,
        group_ids               = EXCLUDED.group_ids,
        inventory_item_group_keys = EXCLUDED.inventory_item_group_keys,
        availability            = EXCLUDED.availability,
        condition_descriptors   = EXCLUDED.condition_descriptors,
        package_weight_and_size = EXCLUDED.package_weight_and_size,
        product_aspects         = EXCLUDED.product_aspects,
        product_brand           = EXCLUDED.product_brand,
        product_description     = EXCLUDED.product_description,
        product_ean             = EXCLUDED.product_ean,
        product_epid            = EXCLUDED.product_epid,
        product_image_urls      = EXCLUDED.product_image_urls,
        product_isbn            = EXCLUDED.product_isbn,
        product_mpn             = EXCLUDED.product_mpn,
        product_subtitle        = EXCLUDED.product_subtitle,
        product_title           = EXCLUDED.product_title,
        product_upc             = EXCLUDED.product_upc,
        product_video_ids       = EXCLUDED.product_video_ids,
        active                  = TRUE,
        updated_at              = now();
    """

    conn = get_db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                for item in items:
                    product = item.get("product") or {}

                    params = {
                        "user_id": user_id,
                        "sync_id": sync_id,
                        "sku": item.get("sku"),

                        "condition": item.get("condition"),
                        "condition_description": item.get("conditionDescription"),
                        "locale": item.get("locale"),
                        "group_ids": item.get("groupIds"),
                        "inventory_item_group_keys": item.get("inventoryItemGroupKeys"),

                        "availability": Json(item.get("availability")) if item.get("availability") is not None else None,
                        "condition_descriptors": Json(item.get("conditionDescriptors")) if item.get("conditionDescriptors") is not None else None,
                        "package_weight_and_size": Json(item.get("packageWeightAndSize")) if item.get("packageWeightAndSize") is not None else None,

                        "product_aspects": Json(product.get("aspects")) if product.get("aspects") is not None else None,
                        "product_brand": product.get("brand"),
                        "product_description": product.get("description"),
                        "product_ean": product.get("ean"),
                        "product_epid": product.get("epid"),
                        "product_image_urls": product.get("imageUrls"),
                        "product_isbn": product.get("isbn"),
                        "product_mpn": product.get("mpn"),
                        "product_subtitle": product.get("subtitle"),
                        "product_title": product.get("title"),
                        "product_upc": product.get("upc"),
                        "product_video_ids": product.get("videoIds"),
                    }

                    if not params["sku"]:
                        logger.warning(
                            f"Skipping inventory item without sku for user_id={user_id}"
                        )
                        continue

                    cur.execute(sql, params)

    finally:
        conn.close()