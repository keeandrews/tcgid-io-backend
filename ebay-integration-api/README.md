# eBay Integration API

This Lambda function handles eBay OAuth integration for users, allowing them to connect their eBay accounts to the platform. It manages the complete OAuth 2.0 flow and stores connection information securely.

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Environment Variables](#environment-variables)
- [Authentication](#authentication)
- [OAuth Flow](#oauth-flow)
- [Endpoints](#endpoints)
  - [CORS Preflight (OPTIONS)](#cors-preflight-options)
  - [Get eBay Account Status](#1-get-ebay-account-status)
  - [Start eBay OAuth Flow](#2-start-ebay-oauth-flow)
  - [Disconnect eBay Account](#3-disconnect-ebay-account)
  - [OAuth Callback](#4-oauth-callback)
- [Error Responses](#error-responses)
- [Frontend Integration Guide](#frontend-integration-guide)
- [Implementation Details](#implementation-details)
- [Important Notes](#important-notes)

## Overview

This API provides endpoints to:
- Check if a user has connected their eBay account
- Initiate the eBay OAuth authorization flow
- Disconnect an eBay account
- Handle OAuth callbacks from eBay

All endpoints require authentication via API Gateway authorizer (Cognito JWT token), except for the OAuth callback endpoint which uses JWT-encoded state parameters.

## Architecture

The Lambda function uses:
- **AWS Secrets Manager** for secure storage of eBay credentials and database connection details
- **PostgreSQL Database** for storing eBay account connections and tokens
- **Custom APIError exception** for consistent error handling
- **APISecrets class** to load and manage secrets from Secrets Manager
- **JWT** for encoding state parameters in OAuth flow
- **eBay Identity API** to fetch user profile information after OAuth

## Environment Variables

The Lambda function requires the following environment variables:

- `APP_REGION`: AWS region where Secrets Manager is located (e.g., `us-east-1`)
- `SECRETS`: Name of the AWS Secrets Manager secret containing:
  - `EBAY_CLIENT_ID`: eBay OAuth application client ID
  - `EBAY_CLIENT_SECRET`: eBay OAuth application client secret
  - `EBAY_RUNAME`: eBay redirect URI (Runame) configured in eBay developer account
  - `JWT_SECRET`: Secret key for encoding/decoding JWT state parameters
  - `DB_HOST`: PostgreSQL database host
  - `DB_NAME`: PostgreSQL database name
  - `DB_USER`: PostgreSQL database username
  - `DB_PASSWORD`: PostgreSQL database password

The secrets are loaded at Lambda initialization time via the `APISecrets` class.

## Authentication

All endpoints (except the OAuth callback) require a valid JWT token in the `Authorization` header. The token is validated by API Gateway, and the user ID is extracted from the token claims.

**Required Header:**
```
Authorization: Bearer <jwt_token>
```

The user ID is automatically extracted from the token's `sub` claim. If no user ID is found, the request will return a `401 Unauthorized` response.

## OAuth Flow

The eBay OAuth flow follows these steps:

1. **Frontend calls `/integrations/ebay/start`** → Receives authorization URL with JWT-encoded state
2. **User is redirected to eBay** → User authorizes the application with requested scopes
3. **eBay redirects to `/integrations/ebay/callback`** → Backend validates state, exchanges code for tokens, fetches user profile
4. **User is redirected to frontend** → With success/denied status in query params

### Requested OAuth Scopes

The API requests the following eBay OAuth scopes:
- `https://api.ebay.com/oauth/api_scope` - Basic API access
- `https://api.ebay.com/oauth/api_scope/sell.inventory` - Manage inventory
- `https://api.ebay.com/oauth/api_scope/sell.account` - Account management
- `https://api.ebay.com/oauth/api_scope/sell.fulfillment` - Order fulfillment
- `https://api.ebay.com/oauth/api_scope/commerce.identity.readonly` - Read user identity

```
┌─────────┐         ┌──────────┐         ┌──────┐         ┌──────────┐
│ Frontend│         │   API    │         │ eBay │         │   API    │
└────┬────┘         └────┬─────┘         └───┬──┘         └────┬─────┘
     │                   │                    │                  │
     │ 1. GET /start     │                    │                  │
     │──────────────────>│                    │                  │
     │                   │                    │                  │
     │ 2. authorizationUrl│                   │                  │
     │<──────────────────│                    │                  │
     │                   │                    │                  │
     │ 3. Redirect user  │                    │                  │
     │───────────────────────────────────────>│                  │
     │                   │                    │                  │
     │                   │                    │ 4. User authorizes│
     │                   │                    │<─────────────────│
     │                   │                    │                  │
     │                   │                    │ 5. Redirect with code
     │                   │<───────────────────────────────────────│
     │                   │                    │                  │
     │                   │ 6. Exchange code   │                  │
     │                   │    for tokens      │                  │
     │                   │───────────────────>│                  │
     │                   │                    │                  │
     │                   │ 7. Tokens received │                  │
     │                   │<───────────────────│                  │
     │                   │                    │                  │
     │ 8. Redirect to    │                    │                  │
     │    frontend       │                    │                  │
     │<──────────────────│                    │                  │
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

### 1. Get eBay Account Status

Retrieves the current eBay account connection status for the authenticated user.

**Endpoint:** `GET /integrations/ebay`

**Headers:**
```
Authorization: Bearer <jwt_token>
Content-Type: application/json
```

**Request Example:**
```bash
curl -X GET \
  https://api.example.com/integrations/ebay \
  -H 'Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...' \
  -H 'Content-Type: application/json'
```

**Success Response (200 OK) - Account Connected:**
```json
{
  "success": true,
  "data": {
    "id": "123",
    "user_id": "user-uuid-here",
    "ebay_username": "ebay_seller_123",
    "ebay_user_id": "ebay_user_id_123",
    "access_token_expires_at": "2024-12-31T23:59:59.000000",
    "refresh_token_expires_at": "2025-12-31T23:59:59.000000",
    "created_at": "2024-01-15T10:30:00.000000",
    "updated_at": "2024-01-20T14:45:00.000000"
  }
}
```

**Success Response (200 OK) - No Account Connected:**
```json
{
  "success": true,
  "data": null
}
```

**Error Response (401 Unauthorized):**
```json
{
  "success": false,
  "data": "Unauthorized"
}
```

---

### 2. Start eBay OAuth Flow

Initiates the eBay OAuth flow by generating an authorization URL. The frontend should redirect the user to this URL.

**Endpoint:** `GET /integrations/ebay/start`

**Headers:**
```
Authorization: Bearer <jwt_token>
Content-Type: application/json
```

**Request Example:**
```bash
curl -X GET \
  https://api.example.com/integrations/ebay/start \
  -H 'Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...' \
  -H 'Content-Type: application/json'
```

**Success Response (200 OK):**
```json
{
  "success": true,
  "data": {
    "authorizationUrl": "https://auth.ebay.com/oauth2/authorize?client_id=...&redirect_uri=...&response_type=code&scope=...&state=..."
  }
}
```

**Frontend Implementation:**
```javascript
async function startEbayOAuth() {
  try {
    const response = await fetch('https://api.example.com/integrations/ebay/start', {
      method: 'GET',
      headers: {
        'Authorization': `Bearer ${userToken}`,
        'Content-Type': 'application/json'
      }
    });
    
    const result = await response.json();
    
    if (result.success && result.data.authorizationUrl) {
      // Redirect user to eBay authorization page
      window.location.href = result.data.authorizationUrl;
    } else {
      console.error('Failed to get authorization URL');
    }
  } catch (error) {
    console.error('Error starting OAuth flow:', error);
  }
}
```

**Error Response (401 Unauthorized):**
```json
{
  "success": false,
  "data": "Unauthorized"
}
```

**Note:** The authorization URL includes a state parameter that expires after 10 minutes (600 seconds). The state is a JWT token (HS256 algorithm) containing:
- `uid`: The user ID extracted from the authenticated request
- `ts`: Unix timestamp of when the state was generated

The state parameter is validated during the callback to ensure security and prevent CSRF attacks.

---

### 3. Disconnect eBay Account

Disconnects the user's eBay account by marking it as inactive. This is an idempotent operation - calling it multiple times will not cause errors.

**Endpoint:** `DELETE /integrations/ebay`

**Headers:**
```
Authorization: Bearer <jwt_token>
Content-Type: application/json
```

**Request Example:**
```bash
curl -X DELETE \
  https://api.example.com/integrations/ebay \
  -H 'Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...' \
  -H 'Content-Type: application/json'
```

**Success Response (200 OK):**
```json
{
  "success": true,
  "data": "eBay integration disconnected"
}
```

**Frontend Implementation:**
```javascript
async function disconnectEbay() {
  try {
    const response = await fetch('https://api.example.com/integrations/ebay', {
      method: 'DELETE',
      headers: {
        'Authorization': `Bearer ${userToken}`,
        'Content-Type': 'application/json'
      }
    });
    
    const result = await response.json();
    
    if (result.success) {
      console.log('eBay account disconnected successfully');
      // Refresh the account status
      await checkEbayStatus();
    } else {
      console.error('Failed to disconnect eBay account');
    }
  } catch (error) {
    console.error('Error disconnecting eBay account:', error);
  }
}
```

**Error Response (401 Unauthorized):**
```json
{
  "success": false,
  "data": "Unauthorized"
}
```

---

### 4. OAuth Callback

This endpoint is called by eBay after the user authorizes or denies the application. It handles the OAuth callback, exchanges the authorization code for tokens, and redirects the user back to the frontend.

**Endpoint:** `GET /integrations/ebay/callback`

**Query Parameters:**
- `code` (string, optional): Authorization code from eBay (present on success)
- `state` (string, required): State parameter containing user ID
- `error` (string, optional): Error code from eBay (present if user denied)
- `error_description` (string, optional): Error description from eBay

**Note:** This endpoint does NOT require authentication headers as it's called directly by eBay's redirect.

**Request Example (Success):**
```
GET /integrations/ebay/callback?code=authorization_code_here&state=jwt_state_token_here
```

**Request Example (User Denied):**
```
GET /integrations/ebay/callback?error=access_denied&error_description=User%20denied%20access&state=jwt_state_token_here
```

**Response (302 Redirect - Success):**
```
HTTP/1.1 302 Found
Location: https://tcgid.io/integrations?ebay=connected
```

**Response (302 Redirect - User Denied):**
```
HTTP/1.1 302 Found
Location: https://tcgid.io/integrations?ebay=denied
```

**Response (400 Bad Request - Missing Parameters):**
```json
{
  "success": false,
  "data": "Missing code or state"
}
```

**Response (400 Bad Request - Invalid State):**
```json
{
  "success": false,
  "data": "Invalid state parameter"
}
```

**Response (400 Bad Request - Expired State):**
```json
{
  "success": false,
  "data": "State parameter expired"
}
```

**Response (502 Bad Gateway - Token Exchange Failed):**
```json
{
  "success": false,
  "data": "Failed to exchange code with eBay"
}
```

**Response (502 Bad Gateway - Missing Tokens in Response):**
```json
{
  "success": false,
  "data": "Missing access_token in eBay response"
}
```

or

```json
{
  "success": false,
  "data": "Missing refresh_token in eBay response"
}
```

**Response (502 Bad Gateway - Invalid Token Response):**
```json
{
  "success": false,
  "data": "Invalid response from eBay token endpoint"
}
```

**Implementation Details:**
- The callback endpoint extracts the user ID from the JWT-encoded state parameter
- After successful token exchange, the API calls eBay's Identity API (`https://apiz.ebay.com/commerce/identity/v1/user/`) to fetch the user's `userId` and `username`
- Tokens and user information are stored in the `user_ebay_accounts` database table
- If the Identity API call fails, the connection is still saved but `ebay_username` and `ebay_user_id` may be null

**Frontend Implementation:**

The frontend should handle the redirect from the callback endpoint. The callback will redirect to:
- `https://tcgid.io/integrations?ebay=connected` - On success
- `https://tcgid.io/integrations?ebay=denied` - If user denied or error occurred

```javascript
// In your integrations page component
useEffect(() => {
  const urlParams = new URLSearchParams(window.location.search);
  const ebayStatus = urlParams.get('ebay');
  
  if (ebayStatus === 'connected') {
    // Show success message
    showNotification('eBay account connected successfully!', 'success');
    // Refresh account status
    checkEbayStatus();
    // Clean up URL
    window.history.replaceState({}, document.title, '/integrations');
  } else if (ebayStatus === 'denied') {
    // Show error message
    showNotification('eBay authorization was cancelled or denied', 'error');
    // Clean up URL
    window.history.replaceState({}, document.title, '/integrations');
  }
}, []);
```

---

## Error Responses

All endpoints follow a consistent error response format:

```json
{
  "success": false,
  "data": "Error message here"
}
```

### Common HTTP Status Codes

- **200 OK**: Request successful
- **302 Found**: Redirect (OAuth callback only)
- **400 Bad Request**: Invalid request parameters
- **401 Unauthorized**: Missing or invalid authentication token
- **404 Not Found**: Endpoint not found
- **500 Internal Server Error**: Server error
- **502 Bad Gateway**: Error communicating with eBay API

### Error Response Examples

**401 Unauthorized:**
```json
{
  "success": false,
  "data": "Unauthorized"
}
```

**404 Not Found:**
```json
{
  "success": false,
  "data": "Not Found"
}
```

**500 Internal Server Error:**
```json
{
  "success": false,
  "data": "Internal Server Error"
}
```

---

## Frontend Integration Guide

### Complete Integration Example

Here's a complete React example showing how to integrate all endpoints:

```javascript
import { useState, useEffect } from 'react';

function EbayIntegration() {
  const [ebayAccount, setEbayAccount] = useState(null);
  const [loading, setLoading] = useState(false);
  const API_BASE_URL = 'https://api.example.com';
  const userToken = localStorage.getItem('authToken'); // Your token storage method

  // Check eBay account status
  const checkEbayStatus = async () => {
    try {
      setLoading(true);
      const response = await fetch(`${API_BASE_URL}/integrations/ebay`, {
        method: 'GET',
        headers: {
          'Authorization': `Bearer ${userToken}`,
          'Content-Type': 'application/json'
        }
      });
      
      const result = await response.json();
      
      if (result.success) {
        setEbayAccount(result.data);
      }
    } catch (error) {
      console.error('Error checking eBay status:', error);
    } finally {
      setLoading(false);
    }
  };

  // Start OAuth flow
  const connectEbay = async () => {
    try {
      setLoading(true);
      const response = await fetch(`${API_BASE_URL}/integrations/ebay/start`, {
        method: 'GET',
        headers: {
          'Authorization': `Bearer ${userToken}`,
          'Content-Type': 'application/json'
        }
      });
      
      const result = await response.json();
      
      if (result.success && result.data.authorizationUrl) {
        // Redirect to eBay authorization page
        window.location.href = result.data.authorizationUrl;
      } else {
        alert('Failed to start eBay connection');
      }
    } catch (error) {
      console.error('Error starting eBay OAuth:', error);
      alert('Error connecting to eBay');
    } finally {
      setLoading(false);
    }
  };

  // Disconnect eBay account
  const disconnectEbay = async () => {
    if (!confirm('Are you sure you want to disconnect your eBay account?')) {
      return;
    }

    try {
      setLoading(true);
      const response = await fetch(`${API_BASE_URL}/integrations/ebay`, {
        method: 'DELETE',
        headers: {
          'Authorization': `Bearer ${userToken}`,
          'Content-Type': 'application/json'
        }
      });
      
      const result = await response.json();
      
      if (result.success) {
        setEbayAccount(null);
        alert('eBay account disconnected successfully');
      } else {
        alert('Failed to disconnect eBay account');
      }
    } catch (error) {
      console.error('Error disconnecting eBay:', error);
      alert('Error disconnecting eBay account');
    } finally {
      setLoading(false);
    }
  };

  // Handle OAuth callback
  useEffect(() => {
    const urlParams = new URLSearchParams(window.location.search);
    const ebayStatus = urlParams.get('ebay');
    
    if (ebayStatus === 'connected') {
      // Show success notification
      alert('eBay account connected successfully!');
      // Refresh account status
      checkEbayStatus();
      // Clean up URL
      window.history.replaceState({}, document.title, window.location.pathname);
    } else if (ebayStatus === 'denied') {
      // Show error notification
      alert('eBay authorization was cancelled or denied');
      // Clean up URL
      window.history.replaceState({}, document.title, window.location.pathname);
    }
  }, []);

  // Load account status on mount
  useEffect(() => {
    checkEbayStatus();
  }, []);

  return (
    <div className="ebay-integration">
      <h2>eBay Integration</h2>
      
      {loading && <p>Loading...</p>}
      
      {ebayAccount ? (
        <div>
          <p>✅ eBay account connected</p>
          <p>Username: {ebayAccount.ebay_username}</p>
          <p>eBay User ID: {ebayAccount.ebay_user_id}</p>
          <p>Connected: {new Date(ebayAccount.created_at).toLocaleDateString()}</p>
          <p>Access Token Expires: {new Date(ebayAccount.access_token_expires_at).toLocaleString()}</p>
          <button onClick={disconnectEbay} disabled={loading}>
            Disconnect eBay Account
          </button>
        </div>
      ) : (
        <div>
          <p>No eBay account connected</p>
          <button onClick={connectEbay} disabled={loading}>
            Connect eBay Account
          </button>
        </div>
      )}
    </div>
  );
}

export default EbayIntegration;
```

### TypeScript Types

If you're using TypeScript, here are the type definitions:

```typescript
interface EbayAccount {
  id: string;
  user_id: string;
  ebay_username: string | null;
  ebay_user_id: string | null;
  access_token_expires_at: string;
  refresh_token_expires_at: string;
  created_at: string;
  updated_at: string;
}

interface ApiResponse<T> {
  success: boolean;
  data: T;
}

interface AuthorizationUrlResponse {
  authorizationUrl: string;
}
```

---

## Implementation Details

### Error Handling

The Lambda uses a custom `APIError` exception class that standardizes error responses:
- `status_code`: HTTP status code to return
- `message`: Error message (string or dict)
- `success`: Boolean flag (always `False` for errors)

All exceptions are caught and converted to `APIError` instances with appropriate status codes and user-friendly messages.

### Secrets Management

The `APISecrets` class loads secrets from AWS Secrets Manager at Lambda initialization. This ensures:
- Secrets are cached across invocations (within the same container)
- No secrets are stored in environment variables
- Centralized secret management

### Database Schema

The `user_ebay_accounts` table stores:
- `user_id`: Primary key, references the authenticated user
- `ebay_username`: eBay username (from Identity API)
- `ebay_user_id`: eBay user ID (from Identity API)
- `scope`: OAuth scopes granted
- `access_token_encrypted`: Encrypted access token
- `access_token_expires_at`: Access token expiration timestamp
- `refresh_token_encrypted`: Encrypted refresh token
- `refresh_token_expires_at`: Refresh token expiration timestamp
- `status`: Account status (`active` or `inactive`)
- `created_at`: Record creation timestamp
- `updated_at`: Record last update timestamp

The disconnect operation sets `status = 'inactive'` rather than deleting the record.

### State Parameter Security

The state parameter uses JWT (HS256) with:
- Secret key from AWS Secrets Manager (`JWT_SECRET`)
- Contains user ID and timestamp
- Validated during callback to prevent CSRF attacks
- Expires after 600 seconds (10 minutes)

### Request Routing

The Lambda handler routes requests based on:
- `event.path`: The API Gateway path (e.g., `/integrations/ebay`)
- `event.httpMethod`: The HTTP method (e.g., `GET`, `DELETE`)

Unmatched routes return a `404 Not Found` error.

## Important Notes

1. **State Parameter Expiration**: The state parameter in the OAuth flow expires after 10 minutes (600 seconds). Users should complete the authorization within this time window.

2. **Token Storage**: Access tokens and refresh tokens are stored encrypted in the PostgreSQL database. The frontend does not receive these tokens for security reasons.

3. **CORS**: All endpoints support CORS and include appropriate headers for cross-origin requests. The OPTIONS handler is automatically supported.

4. **Idempotency**: The disconnect endpoint is idempotent - calling it multiple times will not cause errors. It sets the status to `inactive` if the account is currently `active`.

5. **Error Handling**: Always check the `success` field in the response before accessing `data`. Handle errors appropriately in your frontend.

6. **Redirect URI**: The OAuth callback redirect URI (`EBAY_RUNAME`) must be configured in your eBay developer account and match the value stored in your secrets.

7. **Identity API**: After token exchange, the API attempts to fetch user profile information from eBay's Identity API. If this call fails, the connection is still saved, but `ebay_username` and `ebay_user_id` may be null.

8. **Database Connection**: The Lambda uses connection pooling via `contextlib.closing()` to ensure proper database connection cleanup.

---

## Support

For issues or questions, please contact the development team or refer to the main project documentation.

