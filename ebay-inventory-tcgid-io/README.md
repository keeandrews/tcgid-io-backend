# eBay Inventory API Lambda Function

This AWS Lambda function provides endpoints for retrieving eBay inventory data and triggering inventory synchronization jobs.

## Overview

The eBay Inventory API handles:
- Retrieving paginated eBay inventory items for authenticated users
- Creating new eBay inventory items on behalf of the authenticated user
- Triggering eBay inventory synchronization jobs via AWS Step Functions
- Rate limiting sync jobs to prevent duplicate executions

All endpoints require authentication via AWS Cognito and return responses in a consistent format with CORS headers enabled for frontend integration.

## Architecture

The Lambda function uses:
- **AWS Cognito** for user authentication (via API Gateway authorizer)
- **AWS Secrets Manager** for secure storage of database credentials
- **PostgreSQL** for storing inventory data and job records
- **AWS Step Functions** for orchestrating inventory sync workflows
- **Custom APIError exception** for consistent error handling
- **APISecrets class** to load and manage secrets from Secrets Manager

## Environment Variables

The Lambda function requires the following environment variables:

- `APP_REGION`: AWS region where Secrets Manager and Step Functions are located (e.g., `us-east-1`)
- `SECRETS`: Name of the AWS Secrets Manager secret containing:
  - `DB_HOST`: PostgreSQL database host
  - `DB_NAME`: PostgreSQL database name
  - `DB_USER`: PostgreSQL database user
  - `DB_PASSWORD`: PostgreSQL database password

The secrets are loaded at Lambda initialization time via the `APISecrets` class.

## Response Format

All endpoints return responses in the following format:

```json
{
  "success": boolean,
  "data": object | string
}
```

The HTTP status code indicates the result:
- `200`: Success
- `401`: Unauthorized (missing or invalid authentication)
- `404`: Not Found (invalid endpoint)
- `429`: Too Many Requests (rate limiting for sync jobs)
- `500`: Internal Server Error

All responses include CORS headers:
- `Access-Control-Allow-Origin: *`
- `Access-Control-Allow-Methods: GET, POST, PUT, DELETE, OPTIONS`
- `Access-Control-Allow-Headers: Content-Type, Authorization, X-Requested-With`
- `Access-Control-Max-Age: 3600`

## Base URL & Required Headers

The API Gateway routes all inventory traffic through the following origins:

- Collection endpoints: `https://tcgid.io/api/inventory`
- Nested endpoints: `https://tcgid.io/api/inventory/{proxy+}`

**Every request from the frontend must include:**

```
x-authorization-token: <Cognito ID token>
```

For requests with a body (POST/PUT-equivalent), also include:

```
Content-Type: application/json
```

The Lambda converts `x-authorization-token` into the `Authorization` header expected by eBay (via Cognito authorizer).

## Authentication

All endpoints require authentication via AWS Cognito. The user ID is extracted from the JWT token claims in the API Gateway authorizer context.

**Required Header:**
```
Authorization: Bearer <jwt_token>
```

Or via API Gateway custom authorizer:
```
x-authorization-token: <jwt_token>
```

## Endpoints

### CORS Preflight (OPTIONS)

The Lambda automatically handles OPTIONS requests for CORS preflight. All endpoints support CORS with the following headers:
- `Access-Control-Allow-Origin: *`
- `Access-Control-Allow-Methods: GET, POST, PUT, DELETE, OPTIONS`
- `Access-Control-Allow-Headers: Content-Type, Authorization, X-Requested-With, x-authorization-token`
- `Access-Control-Max-Age: 3600`

**Endpoint:** `OPTIONS /*`

**Response (200):**
Returns empty body with CORS headers.

---

### 1. Get eBay Inventory

Retrieves paginated eBay inventory items for the authenticated user.

**Endpoint:** `GET /inventory`

**Query Parameters:**
- `limit` (optional): Number of items per page (default: 50, minimum: 1)
- `offset` (optional): Number of items to skip (default: 0, minimum: 0)

**Headers:**
```
x-authorization-token: <Cognito ID token>
Content-Type: application/json
```

**Request Example:**
```bash
curl -X GET \
  'https://tcgid.io/api/inventory?limit=25&offset=0' \
  -H 'x-authorization-token: eyJraWQiOiJ4Rll6VjcxMENkd05YVTVwQXNScHNkR2VYN3ZpMEtLQ29BZnh4dG1kd2VNPSIsImFsZyI6IlJTMjU2In0...' \
  -H 'Content-Type: application/json'
```

**Success Response (200 OK):**
```json
{
    "success": true,
    "data": {
        "metadata": {
            "previous": null,
            "next": "/inventory?limit=25&offset=25",
            "total": 150
        },
        "records": [
            {
                "id": 1,
                "user_id": "14383498-0041-700e-2959-7b23205f0782",
                "sync_id": "550e8400-e29b-41d4-a716-446655440000",
                "ebay_item_id": "123456789012",
                "sku": "CCG-001",
                "title": "Magic: The Gathering - Black Lotus",
                "condition": "Near Mint",
                "quantity": 1,
                "price": 50000.00,
                "currency": "USD",
                "active": true,
                "created_at": "2024-01-15T10:30:00.000000",
                "updated_at": "2024-01-20T14:45:00.000000"
            },
            {
                "id": 2,
                "user_id": "14383498-0041-700e-2959-7b23205f0782",
                "sync_id": "550e8400-e29b-41d4-a716-446655440000",
                "ebay_item_id": "123456789013",
                "sku": "CCG-002",
                "title": "Pokemon - Charizard Base Set",
                "condition": "Mint",
                "quantity": 1,
                "price": 15000.00,
                "currency": "USD",
                "active": true,
                "created_at": "2024-01-15T10:31:00.000000",
                "updated_at": "2024-01-20T14:45:00.000000"
            }
        ]
    }
}
```

**Pagination Notes:**
- `previous`: URL path for the previous page (null if on first page)
- `next`: URL path for the next page (null if on last page)
- `total`: Total number of active inventory items for the user
- `records`: Array of inventory items for the current page

**Error Responses:**

*Unauthorized (401):*
```json
{
    "success": false,
    "data": "Unauthorized"
}
```

*Not Found (404):*
```json
{
    "success": false,
    "data": "Not Found"
}
```

**Frontend Integration Example:**
```javascript
async function fetchInventory(limit = 50, offset = 0) {
  try {
    const token = localStorage.getItem('access_token');
    const response = await fetch(
      `https://api.example.com/inventory?limit=${limit}&offset=${offset}`,
      {
        method: 'GET',
        headers: {
          'x-authorization-token': token,
          'Content-Type': 'application/json'
        }
      }
    );
    
    const result = await response.json();
    
    if (result.success) {
      const { metadata, records } = result.data;
      console.log(`Total items: ${metadata.total}`);
      console.log(`Current page: ${records.length} items`);
      
      // Use records for display
      // Use metadata.next and metadata.previous for pagination
      return result.data;
    } else {
      throw new Error(result.data);
    }
  } catch (error) {
    console.error('Error fetching inventory:', error);
    throw error;
  }
}

// Example pagination handler
function handlePagination(nextUrl, previousUrl) {
  if (nextUrl) {
    // Extract offset from nextUrl and fetch next page
    const urlParams = new URLSearchParams(nextUrl.split('?')[1]);
    const offset = parseInt(urlParams.get('offset'));
    const limit = parseInt(urlParams.get('limit'));
    fetchInventory(limit, offset);
  }
}
```

---

### 2. Trigger eBay Inventory Sync

Initiates a new eBay inventory synchronization job. This endpoint:
- Checks if a sync job was created in the last 15 minutes
- Creates a new job record in the `user_jobs` table
- Triggers the AWS Step Function workflow to sync inventory
- Returns the sync job ID for tracking

**Rate Limiting:** Only one sync job can be created per user every 15 minutes.

**Endpoint:** `GET /inventory/sync`

**Headers:**
```
x-authorization-token: <Cognito ID token>
Content-Type: application/json
```

**Request Example:**
```bash
curl -X GET \
  'https://tcgid.io/api/inventory/sync' \
  -H 'x-authorization-token: eyJraWQiOiJ4Rll6VjcxMENkd05YVTVwQXNScHNkR2VYN3ZpMEtLQ29BZnh4dG1kd2VNPSIsImFsZyI6IlJTMjU2In0...' \
  -H 'Content-Type: application/json'
```

**Success Response (200 OK):**
```json
{
    "success": true,
    "data": {
        "user_id": "14383498-0041-700e-2959-7b23205f0782",
        "sync_id": "550e8400-e29b-41d4-a716-446655440000",
        "status": "PENDING"
    }
}
```

**Error Responses:**

*Rate Limited (429 Too Many Requests):*
```json
{
    "success": false,
    "data": "A sync job was recently created. Please wait before starting a new sync."
}
```

*Unauthorized (401):*
```json
{
    "success": false,
    "data": "Unauthorized"
}
```

*Step Function Failure (500):*
```json
{
    "success": false,
    "data": "Failed to start sync job. Please try again later."
}
```

*Not Found (404):*
```json
{
    "success": false,
    "data": "Not Found"
}
```

**Frontend Integration Example:**
```javascript
async function triggerInventorySync() {
  try {
    const token = localStorage.getItem('access_token');
    const response = await fetch(
      'https://tcgid.io/api/inventory/sync',
      {
        method: 'GET',
        headers: {
          'x-authorization-token': token,
          'Content-Type': 'application/json'
        }
      }
    );
    
    const result = await response.json();
    
    if (result.success) {
      const { sync_id, status } = result.data;
      console.log(`Sync job started: ${sync_id}`);
      console.log(`Status: ${status}`);
      
      // Store sync_id for tracking job progress
      // Poll job status or show success message
      return result.data;
    } else {
      // Handle rate limiting
      if (response.status === 429) {
        alert('A sync is already in progress. Please wait 15 minutes before starting a new sync.');
      } else {
        throw new Error(result.data);
      }
    }
  } catch (error) {
    console.error('Error triggering sync:', error);
    throw error;
  }
}

// Example with React
function SyncButton() {
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState(null);
  
  const handleSync = async () => {
    setIsLoading(true);
    setError(null);
    
    try {
      const result = await triggerInventorySync();
      // Show success message
      alert(`Sync started! Job ID: ${result.sync_id}`);
    } catch (err) {
      setError(err.message);
    } finally {
      setIsLoading(false);
    }
  };
  
  return (
    <div>
      <button 
        onClick={handleSync} 
        disabled={isLoading}
      >
        {isLoading ? 'Starting Sync...' : 'Sync eBay Inventory'}
      </button>
      {error && <p style={{color: 'red'}}>{error}</p>}
    </div>
  );
}
```

**Frontend Integration Notes:**
- Store the `sync_id` returned from a successful sync request to track job progress
- Handle 429 responses by showing a user-friendly message about rate limiting
- Consider polling the job status endpoint (if available) to show sync progress
- Disable the sync button for 15 minutes after a successful sync to prevent accidental duplicate requests
- Show loading states during the sync initiation

---

### 3. Create eBay Inventory Item

Creates a brand-new inventory item on eBay and persists the same record in the `ebay_ingestion` table. Each request generates a UUID (`inventory_id`) that is used for both the database `id` and the eBay `sku`.

> **Note:** The payload is proxied to eBay's [`createOrReplaceInventoryItem`](https://developer.ebay.com/api-docs/sell/inventory/resources/inventory_item/methods/createOrReplaceInventoryItem) endpoint. Only fields accepted by that API or stored in `ebay_ingestion` should be included.

**Endpoint:** `POST /inventory`

**Headers:**
```
x-authorization-token: <Cognito ID token>
Content-Type: application/json
```

**Body Requirements:**
- `locale` (optional, defaults to `en_US`; header sent as `en-US`)
- Any combination of the optional Inventory API fields such as `availability`, `condition`, `conditionDescription`, `conditionDescriptors`, `packageWeightAndSize`, `product`, `groupIds`, or `inventoryItemGroupKeys`

> **Request payload format:** `POST /inventory` and `POST /inventory/{sku}` accept the exact same JSON schema. You can use eBay-style camelCase keys (e.g., `conditionDescription`, `packageWeightAndSize`, `product.imageUrls`) or snake_case keys that match the database columns (e.g., `condition_description`, `product_image_urls`). Nested `product` data is optional but preferred for eBay compatibility.

The Lambda issues a `PUT` to eBay’s [`createOrReplaceInventoryItem`](https://developer.ebay.com/api-docs/sell/inventory/resources/inventory_item/methods/createOrReplaceInventoryItem) endpoint. The generated UUID is used as the SKU in the request path, and the `Content-Language` header is automatically normalized (e.g., `en_US` ➜ `en-US`).

**Request Example:**
```bash
curl -X POST \
  'https://tcgid.io/api/inventory' \
  -H 'x-authorization-token: eyJraWQiOi...' \
  -H 'Content-Type: application/json' \
  -d '{
        "locale": "en_US",
        "condition": "NEW",
        "availability": {
          "shipToLocationAvailability": {
            "quantity": 5
          }
        },
        "product": {
          "title": "Pokemon Base Set Charizard",
          "description": "Pulled in 1999. Stored in sleeve.",
          "brand": "Wizards of the Coast",
          "imageUrls": ["https://example.com/images/charizard.jpg"]
        }
      }'
```

**Field Reference (applies to both create and update):**

| Field | Type | Required? | Notes |
| --- | --- | --- | --- |
| `locale` | string | Optional (default `en_US`) | Drives the `Content-Language` header sent to eBay. |
| `condition` | string | Optional | eBay condition enum (e.g., `NEW`, `USED_EXCELLENT`). |
| `conditionDescription` / `condition_description` | string | Optional | Additional detail about condition; required by eBay for some used categories. |
| `availability` | object | Optional | Mirrors eBay's `Availability` type (`shipToLocationAvailability`, `pickupAtLocationAvailability`). |
| `groupIds` / `group_ids` | array\<string> | Optional | Custom grouping metadata stored in DB only. |
| `inventoryItemGroupKeys` / `inventory_item_group_keys` | array\<string> | Optional | Keys referencing eBay inventory groups. |
| `conditionDescriptors` / `condition_descriptors` | array\<object> | Optional | Advanced condition metadata accepted by eBay. |
| `packageWeightAndSize` / `package_weight_and_size` | object | Optional | Required when the listing will use calculated shipping. |
| `product` | object | Optional but recommended | Supports camelCase fields (`title`, `description`, `brand`, `imageUrls`, `upc`, `ean`, `isbn`, `mpn`, `videoIds`, `aspects`). |
| `product_title`, `product_description`, etc. | various | Optional | Snake_case mirrors stored DB columns; useful when building payloads directly from the DB schema. |

**Success Response (201 Created):**
```json
{
  "success": true,
  "data": {
    "id": "9c1a4e24-ff7f-4c7c-8137-5716d8146d08",
    "user_id": "14383498-0041-700e-2959-7b23205f0782",
    "sku": "9c1a4e24-ff7f-4c7c-8137-5716d8146d08",
    "condition": "NEW",
    "locale": "en_US",
    "availability": {
      "shipToLocationAvailability": {
        "quantity": 5
      }
    },
    "product_title": "Pokemon Base Set Charizard",
    "product_description": "Pulled in 1999. Stored in sleeve.",
    "product_brand": "Wizards of the Coast",
    "active": true,
    "created_at": "2025-01-15T15:41:02.874321+00:00",
    "updated_at": "2025-01-15T15:41:02.874321+00:00"
  }
}
```

**Failure Responses to Handle on the Frontend:**

- *Invalid JSON (400):*
  ```json
  {
    "success": false,
    "data": "Invalid JSON payload"
  }
  ```

- *Validation failure returned by eBay (400):*
  ```json
  {
    "success": false,
    "data": "eBay rejected inventory item: shipToLocationAvailability quantity value should be greater than or equal to auction allocation."
  }
  ```

- *Token retrieval or eBay outage (502):*
  ```json
  {
    "success": false,
    "data": "Unable to retrieve eBay access token"
  }
  ```

- *Database persistence failure (500):*
  ```json
  {
    "success": false,
    "data": "Inventory item was created on eBay but failed to persist internally"
  }
  ```

**Frontend Integration Notes:**
- Disable the submit button until the API call resolves to avoid double-posting.
- Surface the returned `data.id` back to the user (the same value is the eBay SKU) so they can cross-link listings.
- Display any `400` error message inline so sellers can immediately correct their payload.
- Treat `502` responses as transient issues (retry/backoff) since they indicate OAuth/remote API errors.
- After a `201` response, refresh the inventory grid using the existing `GET /inventory` endpoint so the newly created record appears immediately.

---

### 4. Update eBay Inventory Item

Updates an existing inventory item identified by `sku`. The request body can include any subset of eBay Inventory API fields; the Lambda merges the payload with the stored record, calls [`createOrReplaceInventoryItem`](https://developer.ebay.com/api-docs/sell/inventory/resources/inventory_item/methods/createOrReplaceInventoryItem) again, and then persists the merged record to `ebay_ingestion`.

**Endpoint:** `POST /inventory/{sku}`

**Path Parameter:**
- `sku` (UUID/string): Inventory item identifier. Must belong to the authenticated user.

**Headers:**
```
x-authorization-token: <Cognito ID token>
Content-Type: application/json
```

**Body Requirements:**
- At least one field to update. The structure can mirror the create payload (e.g., include a `product` object with eBay camelCase keys) or use snake_case fields that match the database columns (e.g., `product_image_urls`).

**Request Example (updating only product images):**
```bash
curl -X POST \
  'https://tcgid.io/api/inventory/c85d441c-150c-4156-9929-e3eeb5aac97e' \
  -H 'x-authorization-token: eyJraWQiOi...' \
  -H 'Content-Type: application/json' \
  -d '{
        "product": {
          "product_image_urls": [
            "https://example.com/images/charizard.jpg"
          ]
        }
      }'
```

**Success Response (200 OK):**
```json
{
  "success": true,
  "data": {
    "id": "c85d441c-150c-4156-9929-e3eeb5aac97e",
    "user_id": "14383498-0041-700e-2959-7b23205f0782",
    "sku": "c85d441c-150c-4156-9929-e3eeb5aac97e",
    "condition": null,
    "condition_description": null,
    "locale": "en_US",
    "group_ids": null,
    "inventory_item_group_keys": null,
    "availability": null,
    "condition_descriptors": null,
    "package_weight_and_size": null,
    "product_aspects": null,
    "product_brand": "Wizards of the Coast",
    "product_description": "Pulled in 1999. Stored in sleeve.",
    "product_ean": null,
    "product_epid": null,
    "product_image_urls": [
      "https://example.com/images/charizard.jpg"
    ],
    "product_isbn": null,
    "product_mpn": null,
    "product_subtitle": null,
    "product_title": "Pokemon Base Set Charizard",
    "product_upc": null,
    "product_video_ids": null,
    "active": true,
    "created_at": "2025-11-19 23:20:38.458914+00:00",
    "updated_at": "2025-11-19 23:25:10.871233+00:00",
    "sync_id": null
  }
}
```

**Failure Responses to Handle:**

- *No fields or invalid JSON (400):*
  ```json
  {
    "success": false,
    "data": "No fields provided for update"
  }
  ```

- *Inventory item not found (404):*
  ```json
  {
    "success": false,
    "data": "Inventory item not found"
  }
  ```

- *eBay validation failure (400):*
  ```json
  {
    "success": false,
    "data": "eBay rejected the inventory update request"
  }
  ```

- *Token retrieval or eBay outage (502):*
  ```json
  {
    "success": false,
    "data": "Failed to reach eBay inventory service"
  }
  ```

- *Database persistence failure (500):*
  ```json
  {
    "success": false,
    "data": "Inventory item was updated on eBay but failed to persist internally"
  }
  ```

**Frontend Integration Notes:**
- Use optimistic UI updates: merge the response payload back into local state after a successful call.
- Only send the fields the user actually changed to avoid unintentional overwrites.
- Surface human-friendly versions of eBay validation errors (code/message pairs) when the API returns `400`.
- Treat `502` errors as transient (retry/backoff) since they originate from token refresh or eBay availability.

---

### 5. Upload Inventory Images for an Existing SKU

Generates presigned S3 upload URLs for an existing inventory item and immediately updates both the database record and the eBay listing so that the newly uploaded images are reflected in the seller experience.

**Endpoint:** `PUT /inventory/{sku}/upload`

**Path Parameter:**
- `sku` (UUID/string): Inventory item identifier. Only one SKU can be updated per request.

**Query Parameters:**
- `filename` (required, repeatable): Provide 1–24 image filenames via repeated `filename` query params (e.g., `?filename=front.png&filename=back.jpg`). Comma-separated strings are also accepted. Each filename must have a supported image extension (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.bmp`, `.tiff`, `.tif`, `.svg`, `.ico`).

**Headers:**
```
x-authorization-token: <Cognito ID token>
Content-Type: application/json
```

**Behavior:**
1. Validates the authenticated user owns an active record in `ebay_ingestion` for the supplied `sku`.
2. Validates each filename’s extension before generating a UUID `upload_id`.
3. Builds S3 presigned `PUT` URLs that write to `secrets.USER_UPLOADS_BUCKET` at `user-uploads/{user_id}/raw/{filename}` with metadata:
   ```json
   {
     "user-id": "<user_id>",
     "inventory-id": "<sku>",
     "upload-id": "<uuid>",
     "action": "INVENTORY-IMAGE-UPLOAD"
   }
   ```
4. Returns a destination URL map for every size the processing pipeline will create (master, 1600, 600, 300, 120).
5. Appends each new master URL (`https://cdn.tcgid.io/user-uploads/{user_id}/{upload_id}/master.png`) to the stored `product_image_urls`, trimming from the beginning until the list is ≤24 entries.
6. Calls eBay’s `createOrReplaceInventoryItem` to sync the refreshed image list, then persists the updated record in `ebay_ingestion`.

**Request Example:**
```bash
curl -X PUT \
  'https://tcgid.io/api/inventory/c85d441c-150c-4156-9929-e3eeb5aac97e/upload?filename=front.png&filename=back.png' \
  -H 'x-authorization-token: eyJraWQiOi...' \
  -H 'Content-Type: application/json'
```

**Success Response (200 OK):**
```json
{
  "success": true,
  "data": {
    "c85d441c-150c-4156-9929-e3eeb5aac97e": [
      {
        "filename": "front.png",
        "upload_id": "c4782a8f-4a8d-4b6a-b9e9-9d82cdad75bb",
        "action": "INVENTORY-IMAGE-UPLOAD",
        "destination_urls": {
          "master": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/c4782a8f-4a8d-4b6a-b9e9-9d82cdad75bb/master.png",
          "1600": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/c4782a8f-4a8d-4b6a-b9e9-9d82cdad75bb/1600.png",
          "600": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/c4782a8f-4a8d-4b6a-b9e9-9d82cdad75bb/600.png",
          "300": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/c4782a8f-4a8d-4b6a-b9e9-9d82cdad75bb/300.png",
          "120": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/c4782a8f-4a8d-4b6a-b9e9-9d82cdad75bb/120.png"
        },
        "presigned_url": "https://secrets-user-uploads-bucket.s3.amazonaws.com/user-uploads/..."
      },
      {
        "filename": "back.png",
        "upload_id": "24ac942a-75de-44b1-9e70-4b60c7db3118",
        "action": "INVENTORY-IMAGE-UPLOAD",
        "destination_urls": {
          "master": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/24ac942a-75de-44b1-9e70-4b60c7db3118/master.png",
          "1600": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/24ac942a-75de-44b1-9e70-4b60c7db3118/1600.png",
          "600": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/24ac942a-75de-44b1-9e70-4b60c7db3118/600.png",
          "300": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/24ac942a-75de-44b1-9e70-4b60c7db3118/300.png",
          "120": "https://cdn.tcgid.io/user-uploads/14383498-0041-700e-2959-7b23205f0782/24ac942a-75de-44b1-9e70-4b60c7db3118/120.png"
        },
        "presigned_url": "https://secrets-user-uploads-bucket.s3.amazonaws.com/user-uploads/..."
      }
    ]
  }
}
```

**Error Responses to Surface:**
- `400`: Missing filenames, more than 24 filenames, or invalid file extensions.
- `401`: Caller is not authenticated.
- `404`: The SKU does not belong to the caller or is inactive.
- `502`: eBay rejection or OAuth/token fetch failure.
- `500`: Rare case where eBay update succeeds but the DB write fails (retry the call so the DB stays in sync).

**Frontend Integration Notes:**
- Always request presigned URLs immediately before uploading so they don’t expire (valid for 60 minutes).
- Use the returned `destination_urls.master` to optimistically append previews to the UI—the backend already enqueued them in `product_image_urls`.
- Because the backend keeps only the 24 most recent images, disable the upload button when the user selects more than 24 files and explain why.
- Upload each file directly to S3 with the returned presigned URL. No request body is required against the Lambda beyond the query params.

---

### 6. Get Single Inventory Item

Retrieves a single inventory record for the authenticated user.

**Endpoint:** `GET /inventory/{sku}`

**Headers:**
```
x-authorization-token: <Cognito ID token>
```

**Request Example:**
```bash
curl -X GET \
  'https://tcgid.io/api/inventory/c85d441c-150c-4156-9929-e3eeb5aac97e' \
  -H 'x-authorization-token: eyJraWQiOi...' 
```

**Success Response (200 OK):**
```json
{
  "success": true,
  "data": {
    "id": "c85d441c-150c-4156-9929-e3eeb5aac97e",
    "user_id": "14383498-0041-700e-2959-7b23205f0782",
    "sku": "c85d441c-150c-4156-9929-e3eeb5aac97e",
    "condition": "NEW",
    "locale": "en_US",
    "product_title": "Pokemon Base Set Charizard",
    "product_brand": "Wizards of the Coast",
    "active": true,
    "created_at": "2025-11-19 23:20:38.458914+00:00",
    "updated_at": "2025-11-19 23:25:10.871233+00:00"
  }
}
```

**Error Responses:**
- `404` when the record does not exist or is inactive.
- `401` when the caller is not authenticated.

---

### 7. Delete eBay Inventory Item

Deletes an inventory item in eBay via [`DELETE /inventory_item/{sku}`](https://developer.ebay.com/api-docs/sell/inventory/resources/inventory_item/methods/deleteInventoryItem) and marks the record inactive locally.

**Endpoint:** `DELETE /inventory/{sku}`

**Headers:**
```
x-authorization-token: <Cognito ID token>
Content-Type: application/json
```

**Flow:**
1. Lambda fetches the record for the user and SKU (must be active).
2. Issues a `DELETE` to eBay’s Inventory API with the user’s OAuth token.
3. On success, updates `ebay_ingestion` to set `active = false`.

**Request Example:**
```bash
curl -X DELETE \
  'https://tcgid.io/api/inventory/c85d441c-150c-4156-9929-e3eeb5aac97e' \
  -H 'x-authorization-token: eyJraWQiOi...'
```

**Success Response (200 OK):**
```json
{
  "success": true,
  "data": {
    "id": "c85d441c-150c-4156-9929-e3eeb5aac97e",
    "sku": "c85d441c-150c-4156-9929-e3eeb5aac97e",
    "active": false,
    "updated_at": "2025-11-19 23:45:12.118274+00:00"
  }
}
```

**Failure Responses:**
- `404` if the record does not exist or is already inactive.
- `502` if eBay rejects the delete request.
- `500` if the eBay delete succeeds but the local database update fails.

---

## Complete Integration Example

### React Component Example

```javascript
import React, { useState, useEffect } from 'react';

function InventoryPage() {
  const [inventory, setInventory] = useState([]);
  const [metadata, setMetadata] = useState(null);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState(null);
  
  const API_BASE_URL = 'https://api.example.com';
  const token = localStorage.getItem('access_token');
  
  const fetchInventory = async (limit = 50, offset = 0) => {
    setLoading(true);
    setError(null);
    
    try {
      const response = await fetch(
        `${API_BASE_URL}/inventory?limit=${limit}&offset=${offset}`,
        {
          headers: {
            'x-authorization-token': token,
            'Content-Type': 'application/json'
          }
        }
      );
      
      const result = await response.json();
      
      if (result.success) {
        setInventory(result.data.records);
        setMetadata(result.data.metadata);
      } else {
        setError(result.data);
      }
    } catch (err) {
      setError('Failed to fetch inventory');
    } finally {
      setLoading(false);
    }
  };
  
  const handleSync = async () => {
    setSyncing(true);
    setError(null);
    
    try {
      const response = await fetch(
        `${API_BASE_URL}/inventory/sync`,
        {
          headers: {
            'x-authorization-token': token,
            'Content-Type': 'application/json'
          }
        }
      );
      
      const result = await response.json();
      
      if (result.success) {
        alert(`Sync started! Job ID: ${result.data.sync_id}`);
        // Refresh inventory after a delay
        setTimeout(() => fetchInventory(), 5000);
      } else {
        if (response.status === 429) {
          setError('A sync is already in progress. Please wait 15 minutes.');
        } else {
          setError(result.data);
        }
      }
    } catch (err) {
      setError('Failed to start sync');
    } finally {
      setSyncing(false);
    }
  };
  
  useEffect(() => {
    fetchInventory();
  }, []);
  
  return (
    <div>
      <div>
        <button onClick={handleSync} disabled={syncing}>
          {syncing ? 'Starting Sync...' : 'Sync eBay Inventory'}
        </button>
        {error && <p style={{color: 'red'}}>{error}</p>}
      </div>
      
      {loading ? (
        <p>Loading inventory...</p>
      ) : (
        <>
          <p>Total Items: {metadata?.total || 0}</p>
          <div>
            {inventory.map(item => (
              <div key={item.id}>
                <h3>{item.title}</h3>
                <p>SKU: {item.sku}</p>
                <p>Price: ${item.price}</p>
                <p>Quantity: {item.quantity}</p>
              </div>
            ))}
          </div>
          
          <div>
            {metadata?.previous && (
              <button onClick={() => {
                const offset = parseInt(new URLSearchParams(metadata.previous.split('?')[1]).get('offset'));
                fetchInventory(50, offset);
              }}>
                Previous
              </button>
            )}
            {metadata?.next && (
              <button onClick={() => {
                const offset = parseInt(new URLSearchParams(metadata.next.split('?')[1]).get('offset'));
                fetchInventory(50, offset);
              }}>
                Next
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}

export default InventoryPage;
```

---

## Error Handling

All endpoints follow a consistent error response format:

```json
{
    "success": false,
    "data": "Error message string"
}
```

Common error scenarios:
- **401 Unauthorized**: Missing or invalid authentication token
- **404 Not Found**: Invalid endpoint path
- **429 Too Many Requests**: Sync job rate limit exceeded (15-minute cooldown)
- **500 Internal Server Error**: Server-side error (database connection, Step Function failure, etc.)

Always check the `success` field in the response before processing data. Handle errors appropriately based on the status code and error message.

