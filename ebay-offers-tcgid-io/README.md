# ebay-offers-tcgid-io

Lambda handler for `https://tcgid.io/api/offers` powered routes. It proxies authenticated user traffic to the eBay Inventory API to create/update/delete offers and keeps the internal `ebay_offers` table synchronized with the eBay state. Offer payloads follow the eBay Inventory API contract for `createOffer`, `updateOffer`, and `deleteOffer` ([docs](https://developer.ebay.com/api-docs/sell/inventory/resources/offer/methods/createOffer)).

## What the Lambda Does

- Authenticates the caller via API Gateway/Lambda authorizer and extracts `user_id` from `requestContext.authorizer.claims.sub`.
- Resolves an eBay OAuth access token by invoking `ebay-oauth-tcgid-io`.
- Forwards offer CRUD operations to eBay, then persists the results in Postgres:
- Creates new eBay offers via `createOffer` and stores metadata in `ebay_offers`.
  - Updates existing offers via `updateOffer`, keeping columns like `pricing_summary`, `tax_info`, etc. aligned with the latest payload.
  - Deletes offers via `deleteOffer` and removes the local row.
- Provides REST responses suitable for the frontend, including pagination for list endpoints.

### Data Dependencies

- `ebay_ingestion` table: supplies valid SKUs (`id` column) scoped to the requesting user. Every offer must reference an existing, active inventory record.
- `ebay_offers` table: defined in `sql_scripts/ebay_offers.mssql`. The lambda automatically maintains:
  - JSONB fields (`pricing_summary`, `tax_info`, `regulatory_info`)
  - `regulatory_info.ebay_offer_id`, which stores the eBay-generated `offerId` used for future updates/deletes.
- AWS Secrets Manager secret (name defined by `SECRETS` env var) with DB credentials and API configuration.
  - Offer responses include `product_image_urls` and `product_title` from the linked `ebay_ingestion` row for convenience.

## REST Surface Area

All endpoints accept/return JSON and require the caller to be authenticated. CORS preflight (`OPTIONS`) is handled automatically.

### GET `https://tcgid.io/api/offers`

List the caller’s offers (active by default).

Query params:

| Param | Description |
| --- | --- |
| `limit` | Results per page (1-200, default 50) |
| `offset` | Zero-based page offset |
| `includeInactive` | Set to `true` to include soft-deleted rows |

Example response:

```json
{
  "success": true,
  "data": {
    "metadata": {
      "limit": 25,
      "offset": 0,
      "returned": 2,
      "total": 2,
      "includeInactive": false,
      "previous": null,
      "next": null
    },
    "records": [
      {
        "id": "0a3f24ae-4cd2-4e55-9f2d-2f05c63a8cf8",
        "sku": "5ce74fa7-9c9b-4f08-8927-91c69f0822c6",
        "marketplace_id": "EBAY_US",
        "format": "FIXED_PRICE",
        "available_quantity": 10,
        "pricing_summary": {
          "price": { "value": "99.99", "currency": "USD" }
        },
        "product_title": "Lumia 950 XL",
        "product_image_urls": [
          "https://cdn.tcgid.io/user-uploads/123/master.png"
        ],
        "regulatory_info": {
          "ebay_offer_id": "3654984136",
          "listingPolicies": {
            "paymentPolicyId": "64*********1"
          }
        },
        "active": true,
        "created_at": "2025-11-19T23:44:10",
        "updated_at": "2025-11-19T23:44:10"
      }
    ]
  }
}
```

### GET `https://tcgid.io/api/offers/{offer_id}`

Fetch a single row (UUID must belong to the caller). Returns the raw database row (JSONB columns are already serialized) plus the joined `product_image_urls` and `product_title` from `ebay_ingestion`.

### POST `https://tcgid.io/api/offers`

Create an offer in eBay, then persist it locally. Required body fields mirror eBay’s `EbayOfferDetailsWithKeys` schema (`sku`, `marketplaceId`, `format`). Additional fields like `pricingSummary`, `listingPolicies`, `tax`, etc. are passed through to eBay and stored in the DB.

- Optional `contentLanguage` (defaults to `en-US`) sets the `Content-Language` header for eBay.
- `sku` must match an active `ebay_ingestion.id` row for the user.

Sample request:

```json
{
  "contentLanguage": "en-US",
  "sku": "5ce74fa7-9c9b-4f08-8927-91c69f0822c6",
  "marketplaceId": "EBAY_US",
  "format": "FIXED_PRICE",
  "categoryId": "30120",
  "listingDuration": "GTC",
  "merchantLocationKey": "SAMPLE-LOCATION",
  "pricingSummary": {
    "price": { "value": "100", "currency": "USD" }
  },
  "listingPolicies": {
    "paymentPolicyId": "64*********1",
    "fulfillmentPolicyId": "7a*********d",
    "returnPolicyId": "6f*********9",
    "bestOfferTerms": { "bestOfferEnabled": true }
  },
  "tax": { "applyTax": true },
  "listingDescription": "Sample Lumia lot",
  "quantityLimitPerBuyer": 5,
  "availableQuantity": 10,
  "storeCategoryNames": ["/shirts", "/accessories"]
}
```

Sample response:

```json
{
  "success": true,
  "data": {
    "record": { "...inserted ebay_offers row..." },
    "ebay": {
      "offerId": "3654984136"
    }
  }
}
```

### POST/PUT `https://tcgid.io/api/offers/{offer_id}`

Updates both eBay and the local row. The body must be a full offer payload (per eBay’s `updateOffer` requirements). The handler forwards the payload to eBay, then applies the same fields to the DB.

Important details:

- `sku` is immutable; attempting to change it results in `400`.
- If you change `marketplaceId` or `format`, the lambda enforces uniqueness for the `(sku, marketplace, format)` tuple.
- `contentLanguage` works the same as in create.

Sample response:

```json
{
  "success": true,
  "data": {
    "record": { "...updated ebay_offers row..." },
    "ebay": { "...raw response from updateOffer (may be empty if 204)..." }
  }
}
```

### DELETE `https://tcgid.io/api/offers/{offer_id}`

Calls eBay `deleteOffer`, then removes the row. Response:

```json
{
  "success": true,
  "data": {
    "deleted": true,
    "offer_id": "0a3f24ae-4cd2-4e55-9f2d-2f05c63a8cf8",
    "ebay_offer_id": "3654984136"
  }
}
```

## Operational Notes & Error Handling

- All responses share the `{ "success": bool, "data": ... }` contract used elsewhere in the project.
- Errors from eBay are surfaced with helpful messages (the lambda inspects `errors`/`warnings` arrays returned by the API).
- If an offer row is missing `regulatory_info.ebay_offer_id`, update/delete calls will fail fast so we never desync eBay and Postgres.
- Delete calls treat a 404 from eBay as success (eBay not finding the offer is acceptable; we still remove the local record).
- Logging includes the user id, method, path, and truncated eBay payloads for easier CloudWatch debugging.

## Testing Tips

1. Ensure you have at least one active inventory record (via `ebay-inventory-tcgid-io`) so you have a valid SKU/UUID.
2. Use the same bearer token flow the frontend uses to call `https://tcgid.io/api/offers`.
3. Verify the eBay state (via Seller Hub or `getOffer`) after create/update/delete to confirm the lambda kept both systems in sync.


