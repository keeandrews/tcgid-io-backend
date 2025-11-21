# TCGID.io Serverless Platform

This repository houses the Lambda functions, supporting workflows, and SQL assets that power the tcgid.io commerce automation experience. The system is entirely serverless: a React single-page application (SPA) lives in AWS Amplify, every backend endpoint is handled by Amazon API Gateway + AWS Lambda, and shared state sits in Amazon RDS for PostgreSQL. This document explains how requests reach each Lambda, what purpose every function serves, and how the surrounding AWS services (S3, Secrets Manager, Cognito, SES, Step Functions, etc.) fit together.

## Table of Contents

1. [Platform Overview](#platform-overview)
2. [Front-door Request Flow](#front-door-request-flow)
3. [Architecture Diagram](#architecture-diagram)
4. [Lambda Catalog](#lambda-catalog)
5. [Service Deep Dives](#service-deep-dives)
   - [middleware-tcgid-io](#middleware-tcgid-io)
   - [auth-api-tcgid-io](#auth-api-tcgid-io)
   - [ebay-integration-api](#ebay-integration-api)
   - [ebay-inventory-tcgid-io](#ebay-inventory-tcgid-io)
   - [ebay-offers-tcgid-io](#ebay-offers-tcgid-io)
   - [ebay-oauth-tcgid-io](#ebay-oauth-tcgid-io)
   - [inventory-sync workers](#inventory-sync-workers)
6. [Shared Data & Secrets](#shared-data--secrets)
7. [Helpful References](#helpful-references)

## Platform Overview

- **Frontend** – `tcgid.io` is a React SPA hosted by AWS Amplify (static files in S3 with CloudFront). It authenticates users through Cognito and stores the resulting ID token locally.
- **Proxy edge** – `api-proxy.tcgid.io` is an Amazon API Gateway **HTTP API** backed by `middleware-tcgid-io`, a FastAPI-based Lambda. It terminates browser traffic, adds the internal `x-api-key`, forwards the user’s `x-authorization-token`, and enforces CORS.
- **Primary API** – `api.tcgid.io` is an Amazon API Gateway **REST API**. Most routes are protected by a Cognito authorizer so only authenticated user traffic can execute business Lambdas.
- **Business capabilities** – Dedicated Lambdas handle auth, eBay account linking, inventory ingestion and uploads, offer CRUD, and long-running syncs. They all share an AWS Secrets Manager secret and a Postgres database, and many of them orchestrate work via AWS Step Functions.

## Front-door Request Flow

1. **tcgid.io (React + Amplify)** renders the SPA, and every XHR/fetch call includes the Cognito ID token in the `x-authorization-token` header when the user is logged in.
2. **api-proxy.tcgid.io (API Gateway HTTP API → middleware-tcgid-io Lambda)** receives that request. The FastAPI app attaches the private `x-api-key`, forwards the original token, fans out to the upstream REST API, and mirrors CORS headers both ways.
3. **api.tcgid.io (API Gateway REST API)** validates the JWT via a Cognito authorizer for any user-only routes. Public routes such as `/auth/login` skip the authorizer but still benefit from the same Lambda infrastructure.
4. **Business Lambdas** run with least-privilege IAM, load credentials from Secrets Manager, talk to Postgres, S3, Step Functions, and eBay, and respond using the `{ "success": bool, "data": ... }` contract expected by the frontend.

## Architecture Diagram

```mermaid
%%{init: {'theme': 'neutral', 'flowchart': {'htmlLabels': true, 'curve': 'basis'}, 'securityLevel': 'loose'}}%%
flowchart LR
    subgraph Client["Customer Experience"]
        ReactAmplify["<div style='text-align:center'><img src='https://raw.githubusercontent.com/devicons/devicon/master/icons/react/react-original.svg' width='34'/>&nbsp;<img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Amplify_48.svg' width='34'/><br/><strong>tcgid.io SPA</strong><br/>React on AWS Amplify</div>"]
    end

    subgraph Edge["API Edge"]
        HTTPAPI["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Networking-Content-Delivery/48/Arch_Amazon-API-Gateway_48.svg' width='34'/><br/><strong>API Gateway HTTP API</strong><br/>api-proxy.tcgid.io</div>"]
        Middleware["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='34'/><br/><strong>middleware-tcgid-io</strong><br/>FastAPI proxy Lambda</div>"]
        RESTAPI["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Networking-Content-Delivery/48/Arch_Amazon-API-Gateway_48.svg' width='34'/><br/><strong>API Gateway REST API</strong><br/>api.tcgid.io</div>"]
        Cognito["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Security-Identity-Compliance/48/Arch_Amazon-Cognito_48.svg' width='34'/><br/><strong>Amazon Cognito</strong><br/>User pool & authorizer</div>"]
        SES["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Application-Integration/48/Arch_Amazon-Simple-Email-Service_48.svg' width='34'/><br/><strong>Amazon SES</strong><br/>Verification & reset mail</div>"]
    end

    subgraph CoreLambdas["Business Lambdas"]
        AuthLambda["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='28'/><br/><strong>auth-api</strong><br/>/auth/*</div>"]
        IntegrationLambda["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='28'/><br/><strong>ebay-integration</strong><br/>/integrations/ebay*</div>"]
        InventoryLambda["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='28'/><br/><strong>ebay-inventory</strong><br/>/inventory*</div>"]
        OffersLambda["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='28'/><br/><strong>ebay-offers</strong><br/>/offers*</div>"]
        OAuthLambda["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='28'/><br/><strong>ebay-oauth</strong><br/>token broker</div>"]
        PageLambda["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='28'/><br/><strong>inventory page import</strong></div>"]
        CleanupLambda["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Compute/48/Arch_AWS-Lambda_48.svg' width='28'/><br/><strong>inventory cleanup</strong></div>"]
    end

    StepFunctions["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Application-Integration/48/Arch_AWS-Step-Functions_48.svg' width='34'/><br/><strong>InventorySync State Machine</strong></div>"]
    Secrets["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Security-Identity-Compliance/48/Arch_AWS-Secrets-Manager_48.svg' width='34'/><br/><strong>AWS Secrets Manager</strong><br/>DB, eBay, JWT secrets</div>"]
    Postgres["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Database/48/Arch_Amazon-RDS_48.svg' width='34'/><br/><strong>Amazon RDS (PostgreSQL)</strong><br/>user_jobs, ebay_ingestion,<br/>ebay_offers, user_ebay_accounts</div>"]
    S3Uploads["<div style='text-align:center'><img src='https://raw.githubusercontent.com/icacho-dev/aws-architecture-icons/main/Architecture-Service-Icons_02072025/Arch_Storage/48/Arch_Amazon-Simple-Storage-Service_48.svg' width='34'/><br/><strong>Amazon S3</strong><br/>cdn.tcgid.io user uploads</div>"]

    ReactAmplify -- "https://api-proxy.tcgid.io\nHTTPS + optional JWT" --> HTTPAPI
    HTTPAPI -- "Lambda integration" --> Middleware
    Middleware -- "Adds x-api-key\npasses x-authorization-token" --> RESTAPI
    RESTAPI -- "JWT validation" --> Cognito
    Cognito -- "Email/OTP delivery" --> SES

    RESTAPI --> AuthLambda
    RESTAPI --> IntegrationLambda
    RESTAPI --> InventoryLambda
    RESTAPI --> OffersLambda

    AuthLambda -- "Sign-up/login flows" --> Cognito
    InventoryLambda -- "StartExecution" --> StepFunctions
    InventoryLambda -- "Invoke for eBay token" --> OAuthLambda
    OffersLambda -- "Invoke for eBay token" --> OAuthLambda
    StepFunctions --> OAuthLambda
    StepFunctions --> PageLambda
    StepFunctions --> CleanupLambda

    InventoryLambda -- "Presigned upload URLs" --> S3Uploads

    IntegrationLambda --> Postgres
    InventoryLambda --> Postgres
    OffersLambda --> Postgres
    OAuthLambda --> Postgres
    PageLambda --> Postgres
    CleanupLambda --> Postgres

    Secrets --> AuthLambda
    Secrets --> IntegrationLambda
    Secrets --> InventoryLambda
    Secrets --> OffersLambda
    Secrets --> OAuthLambda
    Secrets --> PageLambda
    Secrets --> CleanupLambda
```

## Lambda Catalog

| Lambda | Location | Public entry points / triggers | Purpose & Key AWS dependencies |
| --- | --- | --- | --- |
| `middleware-tcgid-io` | `middleware-tcgid-io/middleware.py` | All verbs on `https://api-proxy.tcgid.io/{proxy+}` | FastAPI proxy that adds `x-api-key`, forwards `x-authorization-token`, mirrors CORS, and relays responses between the SPA and the upstream REST API. Uses API Gateway HTTP API and `httpx` to fan out. |
| `auth-api-tcgid-io` | `auth-api-tcgid-io/lambda_function.py` | `/auth/signup`, `/auth/verify`, `/auth/login`, `/auth/forgot-password`, `/auth/reset-password` | Implements the entire Cognito user lifecycle (sign-up, verification, login, password reset). Pulls Cognito client IDs from Secrets Manager and relies on Cognito + SES for email delivery. |
| `ebay-integration-api` | `ebay-integration-api/lambda_function.py` | `/integrations/ebay`, `/integrations/ebay/start`, `/integrations/ebay/callback`, `/integrations/ebay` (DELETE) | Guides users through the eBay OAuth 2.0 link/unlink flow, stores tokens + scopes in Postgres (`user_ebay_accounts`), and protects routes with the Cognito authorizer. Uses Secrets Manager (DB + eBay app creds) and calls the eBay Identity API. |
| `ebay-inventory-tcgid-io` | `ebay-inventory-tcgid-io/lambda_function.py` | `/inventory`, `/inventory/{sku}`, `/inventory/sync`, `/inventory/{sku}/upload` | Lets users list/update inventory records, request sync jobs, and generate presigned S3 upload URLs. Starts the `InventorySync` Step Functions state machine, calls `ebay-oauth` for tokens, touches `ebay_ingestion` & `user_jobs`, and writes user asset URLs to the `cdn.tcgid.io` bucket. |
| `ebay-offers-tcgid-io` | `ebay-offers-tcgid-io/lambda_function.py` | `/offers`, `/offers/{offer_id}` (GET/POST/PUT/DELETE) | Creates, updates, lists, and deletes eBay offers for the authenticated seller. Keeps the local `ebay_offers` table in sync, enriches responses with `ebay_ingestion` data, and always resolves a fresh eBay OAuth token via `ebay-oauth`. |
| `ebay-oauth-tcgid-io` | `ebay-oauth-tcgid-io/lambda_function.py` | Invoked programmatically (no public API Gateway route) | Central token broker. Looks up `user_ebay_accounts`, decides whether to reuse or refresh tokens, updates Postgres on refresh, and returns a ready-to-use access token to its callers (Lambdas or Step Functions). |
| `inventory-sync/ebay-inventory-page-import` | `inventory-sync/ebay-inventory-page-import/lambda_function.py` | `InventorySync` Step Functions task state | Fetches a single page from eBay’s inventory API using the access token, upserts each item into `ebay_ingestion`, and yields state back to Step Functions so another page (or finish) can run. |
| `inventory-sync/ebay-inventory-cleanup` | `inventory-sync/ebay-inventory-cleanup/lambda_function.py` | Final task in `InventorySync` Step Functions | After a sync completes, marks every stale `ebay_ingestion` row for that user inactive (if it wasn’t seen in the latest sync). |

## Service Deep Dives

### middleware-tcgid-io

- **What it is**: A FastAPI application deployed inside Lambda via Mangum (see `middleware-tcgid-io/middleware.py`).
- **Why it exists**: Keeps the SPA API surface stable (`api-proxy.tcgid.io`), hides the upstream API key from browsers, and gives us a central point to log, rate-limit, or transform requests before they hit business Lambdas.
- **Key behaviors**:
  - Handles CORS preflight (`OPTIONS`) locally for snappy responses.
  - Copies any `x-authorization-token` header so Cognito can still authorize the upstream call.
  - Adds only the headers the upstream API expects (`x-api-key`, sanitized `content-type`), reducing accidental header bloat.
- **Dependencies**: `INTERNAL_API_KEY` in Lambda env vars, API Gateway HTTP API, `httpx` for outbound calls.

### auth-api-tcgid-io

- **User-facing routes**: `/auth/signup`, `/auth/verify`, `/auth/login`, `/auth/forgot-password`, `/auth/reset-password`.
- **Responsibilities**:
  - Wraps Cognito sign-up, confirmation, login, and password reset flows with friendlier error messages and a consistent JSON response envelope.
  - Validates inputs, maps Cognito exceptions to HTTP status codes, and ensures we never leak raw AWS errors to the UI.
  - Relies on Cognito + Amazon SES (triggered by Cognito) to deliver verification emails and password reset codes.
- **Notable design choices**:
  - Secrets (Cognito client ID) come from AWS Secrets Manager via the shared `SECRETS` ARN.
  - The Lambda refuses to run if the client ID is missing, which prevents partially configured deployments from accepting traffic.
  - Every response includes the standard CORS headers so the SPA can call these endpoints directly without going through the middleware if needed (e.g., local development).

### ebay-integration-api

- **User-facing routes**: `/integrations/ebay` (GET/DELETE), `/integrations/ebay/start`, and `/integrations/ebay/callback`.
- **Responsibilities**:
  - Reads/writes the `user_ebay_accounts` table to know whether a user already connected eBay, their username, and when tokens expire.
  - Generates JWT-encoded state values (signed with a `JWT_SECRET` stored in Secrets Manager) so the OAuth callback can be validated without server-side session state.
  - Exchanges OAuth codes for access + refresh tokens, fetches seller identity from eBay’s Identity API, and stores encrypted tokens + scope in Postgres.
  - Supports disconnecting (soft-deleting) an account so the UI stays in sync with regulatory requirements.
- **AWS integrations**: Secrets Manager (DB + eBay creds), Cognito-backed API Gateway authorizer, Step Functions (indirectly, because this data powers inventory sync permissions), and CloudWatch logging for auditing OAuth attempts.

### ebay-inventory-tcgid-io

- **User-facing routes**:
  - `GET /inventory` – paginated list with `limit`/`offset`.
  - `GET /inventory/{sku}` – record detail.
  - `GET /inventory/sync` – rate-limited endpoint that creates a `user_jobs` row and kicks off the `InventorySync` Step Functions execution.
  - `PUT /inventory/{sku}/upload` – accepts `filename` query params, generates presigned S3 upload URLs, and updates the eBay inventory record with the new image list.
- **Responsibilities**:
  - Acts as the façade between the SPA and the eBay Sell Inventory API, enforcing per-user access, schema validation, and pagination metadata.
  - Builds eBay payloads, invokes eBay over HTTPS, and stores/updates the normalized record in `ebay_ingestion`.
  - Protects expensive operations: demo users cannot perform uploads, sync jobs are limited to once every 15 minutes, and errors from eBay are surfaced with actionable messaging.
  - Interacts with S3 by generating presigned `put_object` URLs for the `USER_UPLOADS_BUCKET`, then telling the frontend where the resized versions will be hosted (`https://cdn.tcgid.io/user-uploads/...`).
  - When a sync is requested, inserts a new `user_jobs` row, launches `arn:aws:states:us-east-1:777666076796:stateMachine:InventorySync`, and returns the `sync_id` so the frontend can poll job status.
- **AWS integrations**: Secrets Manager, Lambda-to-Lambda invoke (`ebay-oauth-tcgid-io`), Step Functions, S3, Cognito authorizer, and RDS PostgreSQL.

### ebay-offers-tcgid-io

- **User-facing routes**: `/offers` (GET list + POST create), `/offers/{offer_id}` (GET/PUT/DELETE).
- **Responsibilities**:
  - Ensures the requester owns the underlying SKU (`ebay_ingestion.id`) before allowing an offer operation.
  - Transparently calls `ebay-oauth-tcgid-io` to guarantee the eBay access token is valid for every request.
  - Proxies offer payloads to the eBay Inventory API (`createOffer`, `updateOffer`, `deleteOffer`) and stores structured results in the local `ebay_offers` table (see `sql-scripts/ebay_offers.mssql`).
  - Augments list/detail responses with helpful presentation data (thumbnail URLs, product titles) so the SPA doesn’t need extra round-trips.
  - Keeps the database in sync even when eBay responds with partial success (e.g., HTTP 204 bodies).
- **AWS integrations**: Secrets Manager, Cognito authorizer, Lambda-to-Lambda invocation of `ebay-oauth`, Postgres.

### ebay-oauth-tcgid-io

- **Trigger**: Internal only—invoked synchronously by other Lambdas or by Step Functions task states.
- **Responsibilities**:
  - Reads `user_ebay_accounts` to understand access/refresh expiry (stored as Unix timestamps) and decides whether to reuse or refresh.
  - When refresh is required, calls eBay’s OAuth token endpoint with client credentials stored in Secrets Manager, updates the access-token columns, and returns the fresh token along with the `sync_id` (if provided in the invocation).
  - Raises descriptive errors when credentials are missing, tokens are expired, or the user has no active account, so callers can relay clear status to the UI.
- **AWS integrations**: Secrets Manager, Postgres, CloudWatch logging.

### inventory-sync workers

The long-running eBay inventory import is coordinated by the `InventorySync` Step Functions state machine:

1. **Token preparation** – Step Functions invokes `ebay-oauth-tcgid-io` to fetch (or refresh) the eBay access token for the user who requested a sync.
2. **Page-by-page ingestion** – Step Functions repeatedly calls `inventory-sync/ebay-inventory-page-import` until the eBay API returns no `next` link. Each invocation:
   - Requests the `inventoryItems` page indicated by the state input.
   - Upserts every item into `ebay_ingestion` (via `psycopg2` and lots of JSONB columns).
   - Tracks `total_processed` so monitoring/alerts can be tied to throughput.
3. **Cleanup** – `inventory-sync/ebay-inventory-cleanup` marks any previously active rows (for that user) inactive if their `sync_id` doesn’t match the job that just finished. This keeps the UI accurate without deleting historical data.

This pattern keeps each Lambda focused, retries failures automatically, and lets CloudWatch + Step Functions visualize progress per user.

## Shared Data & Secrets

- **Amazon RDS for PostgreSQL** – All business Lambdas connect via credentials stored in Secrets Manager. Key tables are defined under `sql-scripts/`:
  - `inventory_ingestion.mssql` – schema for the normalized eBay inventory records.
  - `ebay_offers.mssql` – offer metadata + eBay `offerId`.
  - `user_jobs.mssql` – one row per pending/completed sync job (used for rate limiting and user messaging).
  - `ebay_credentials.mssql` – parts of `user_ebay_accounts` schema.
- **AWS Secrets Manager** – Single JSON secret referenced by the `SECRETS` environment variable in every Lambda. Contains DB credentials, eBay API credentials, Cognito client IDs, JWT signing secrets, and convenience constants such as `USER_UPLOADS_BUCKET`.
- **Amazon S3 (`cdn.tcgid.io` bucket)** – Receives presigned uploads from the SPA, where a downstream image-processing pipeline can resize/save assets before the inventory record references them.
- **Amazon SES** – Cognito relies on SES to send sign-up verifications and password reset codes. Because the `auth-api` Lambda wraps Cognito flows, SES indirectly powers every transactional email in the auth experience.
- **CloudWatch & Step Functions** – Provide structured logging and execution traces that make it easy for product and support teammates to understand where a given user flow is within a sync or onboarding journey.

## Helpful References

- Sample events for local testing live under `events/` (e.g., `events/signup.json`, `events/ebay-sync.json`).
- SQL table definitions are under `sql-scripts/` for quick reference or migrations.
- Each Lambda directory (`auth-api-tcgid-io`, `ebay-inventory-tcgid-io`, etc.) contains deeper README files when you need endpoint-by-endpoint payload examples.

With this document and the diagram above, non-engineering teammates can trace any user action—from clicking “Sync inventory” in the React app to the specific Lambda, Step Functions state, and database table that make it happen. Developers can use the same map to find the right directory, secrets, and downstream resources when building new capabilities.

