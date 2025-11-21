# Middleware Lambda Function

This AWS Lambda function acts as a proxy middleware between frontend applications and the upstream API Gateway. It handles request forwarding, authentication token management, and CORS headers for seamless frontend integration.

## Table of Contents

- [Overview](#overview)
- [How It Works](#how-it-works)
- [Authentication](#authentication)
- [Request Flow](#request-flow)
- [Frontend Integration](#frontend-integration)
  - [Base URL](#base-url)
  - [Required Headers](#required-headers)
  - [Authentication Headers](#authentication-headers)
  - [Making Requests](#making-requests)
- [CORS Support](#cors-support)
- [Error Handling](#error-handling)
- [Environment Variables](#environment-variables)
- [Example Requests](#example-requests)
- [Best Practices](#best-practices)

## Overview

The middleware Lambda function provides:

- **Request Proxying**: Forwards all requests to the upstream API Gateway
- **Authentication Token Forwarding**: Passes `x-authorization-token` header for Cognito authorizer validation
- **Internal API Key Management**: Automatically adds `x-api-key` header (not exposed to frontend)
- **CORS Headers**: Adds CORS headers to all responses for cross-origin requests
- **OPTIONS Preflight Handling**: Automatically handles CORS preflight requests

## How It Works

```
┌─────────┐         ┌──────────┐         ┌──────────────┐         ┌──────────┐
│Frontend │         │Middleware│         │API Gateway  │         │  Lambda  │
│         │         │  Lambda  │         │  (Upstream)  │         │ Function │
└────┬────┘         └────┬─────┘         └──────┬───────┘         └────┬─────┘
     │                   │                       │                      │
     │ 1. HTTP Request   │                       │                      │
     │    + Headers      │                       │                      │
     │──────────────────>│                       │                      │
     │                   │                       │                      │
     │                   │ 2. Add x-api-key      │                      │
     │                   │    Forward x-auth-token│                      │
     │                   │──────────────────────>│                      │
     │                   │                       │                      │
     │                   │                       │ 3. Validate token    │
     │                   │                       │    (Cognito)         │
     │                   │                       │─────────────────────>│
     │                   │                       │                      │
     │                   │                       │ 4. Process request   │
     │                   │                       │<─────────────────────│
     │                   │                       │                      │
     │                   │ 5. Response + CORS    │                      │
     │                   │<──────────────────────│                      │
     │                   │                       │                      │
     │ 6. Response       │                       │                      │
     │<──────────────────│                       │                      │
```

## Authentication

The middleware supports authentication via the `x-authorization-token` header, which contains a JWT token from AWS Cognito. The token is forwarded to the upstream API Gateway, where a Cognito authorizer validates it and extracts user claims.

**Important Notes:**
- The middleware does **not** validate tokens itself - validation happens at the API Gateway level
- The `x-authorization-token` header is case-insensitive
- Public endpoints (like `/auth/login`, `/auth/signup`) do not require the token
- Protected endpoints require a valid token in the `x-authorization-token` header

## Request Flow

1. **Frontend sends request** to middleware endpoint with optional `x-authorization-token` header
2. **Middleware adds `x-api-key`** header (from environment variable, not visible to frontend)
3. **Middleware forwards `x-authorization-token`** if present in the request
4. **Request is forwarded** to upstream API Gateway
5. **API Gateway validates token** via Cognito authorizer (if token present)
6. **API Gateway invokes target Lambda** with user claims in `requestContext.authorizer.claims`
7. **Response is returned** through middleware with CORS headers added

## Frontend Integration

### Base URL

The middleware endpoint URL should be configured in your frontend application. This is the base URL for all API requests.

**Example:**
```
https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod
```

### Required Headers

All requests should include:

```javascript
{
  'Content-Type': 'application/json'
}
```

### Authentication Headers

For authenticated requests, include the JWT token:

```javascript
{
  'Content-Type': 'application/json',
  'x-authorization-token': '<jwt_token_from_cognito>'
}
```

**Note:** The token should be the raw JWT string (not prefixed with "Bearer").

### Making Requests

#### JavaScript/TypeScript Example

```typescript
// Base configuration
const API_BASE_URL = 'https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod';

// Helper function to get auth token (from your auth context/store)
function getAuthToken(): string | null {
  // Retrieve from your auth state management (e.g., Redux, Context, localStorage)
  return localStorage.getItem('idToken') || null;
}

// Generic API request function
async function apiRequest<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const token = getAuthToken();
  
  const headers: HeadersInit = {
    'Content-Type': 'application/json',
    ...(token && { 'x-authorization-token': token }),
    ...options.headers,
  };

  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    ...options,
    headers,
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ message: 'Request failed' }));
    throw new Error(error.message || `HTTP ${response.status}`);
  }

  return response.json();
}

// Example: Public endpoint (login)
async function login(email: string, password: string) {
  return apiRequest('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  });
}


async function getUserProfile() {
  return apiRequest('/user/profile', {
    method: 'GET',
  });
}
```

#### React Hook Example

```typescript
import { useState, useEffect } from 'react';

function useApi<T>(endpoint: string, options?: RequestInit) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);

  useEffect(() => {
    const fetchData = async () => {
      try {
        setLoading(true);
        const token = localStorage.getItem('idToken');
        
        const response = await fetch(
          `${API_BASE_URL}${endpoint}`,
          {
            ...options,
            headers: {
              'Content-Type': 'application/json',
              ...(token && { 'x-authorization-token': token }),
              ...options?.headers,
            },
          }
        );

        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }

        const result = await response.json();
        setData(result);
      } catch (err) {
        setError(err as Error);
      } finally {
        setLoading(false);
      }
    };

    fetchData();
  }, [endpoint]);

  return { data, loading, error };
}

// Usage
function UserProfile() {
  const { data, loading, error } = useApi('/user/profile');

  if (loading) return <div>Loading...</div>;
  if (error) return <div>Error: {error.message}</div>;
  
  return <div>{JSON.stringify(data)}</div>;
}
```

#### Axios Example

```typescript
import axios from 'axios';

// Create axios instance
const apiClient = axios.create({
  baseURL: 'https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod',
  headers: {
    'Content-Type': 'application/json',
  },
});

// Add request interceptor to include auth token
apiClient.interceptors.request.use((config) => {
  const token = localStorage.getItem('idToken');
  if (token) {
    config.headers['x-authorization-token'] = token;
  }
  return config;
});

// Add response interceptor for error handling
apiClient.interceptors.response.use(
  (response) => response.data,
  (error) => {
    if (error.response?.status === 401) {
      // Handle unauthorized - redirect to login
      window.location.href = '/login';
    }
    return Promise.reject(error);
  }
);

// Usage
async function getUserProfile() {
  try {
    const data = await apiClient.get('/user/profile');
    return data;
  } catch (error) {
    console.error('Failed to fetch profile:', error);
    throw error;
  }
}
```

## CORS Support

The middleware automatically adds CORS headers to all responses:

```
Access-Control-Allow-Origin: *
Access-Control-Allow-Methods: GET, POST, PUT, DELETE, PATCH, OPTIONS
Access-Control-Allow-Headers: Content-Type, Authorization, X-Requested-With
Access-Control-Max-Age: 3600
```

**OPTIONS Preflight Requests:**
The middleware automatically handles CORS preflight (OPTIONS) requests, so you don't need to handle them in your frontend code.

## Error Handling

### HTTP Status Codes

The middleware passes through status codes from the upstream API:

- `200`: Success
- `201`: Created
- `400`: Bad Request
- `401`: Unauthorized (invalid or missing token)
- `403`: Forbidden (valid token but insufficient permissions)
- `404`: Not Found
- `500`: Internal Server Error
- `502`: Bad Gateway (upstream API error)

### Error Response Format

Error responses from upstream APIs follow this format:

```json
{
  "success": false,
  "data": "Error message here"
}
```

### Frontend Error Handling Example

```typescript
async function handleApiRequest<T>(
  endpoint: string,
  options?: RequestInit
): Promise<T> {
  try {
    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        'x-authorization-token': getAuthToken() || '',
        ...options?.headers,
      },
    });

    const data = await response.json();

    if (!response.ok) {
      // Handle specific error cases
      if (response.status === 401) {
        // Token expired or invalid - redirect to login
        localStorage.removeItem('idToken');
        window.location.href = '/login';
        throw new Error('Unauthorized');
      }

      if (response.status === 403) {
        throw new Error('Access forbidden');
      }

      // Generic error
      throw new Error(data.data || data.message || 'Request failed');
    }

    return data;
  } catch (error) {
    if (error instanceof Error) {
      throw error;
    }
    throw new Error('Network error');
  }
}
```

## Environment Variables

The middleware Lambda requires the following environment variable:

- `INTERNAL_API_KEY`: Internal API key added to all upstream requests (not exposed to frontend)

**Note:** This is configured server-side and is not accessible from the frontend.

## Example Requests

### Public Endpoint (No Authentication Required)

**Sign Up:**
```bash
curl -X POST \
  https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod/auth/signup \
  -H 'Content-Type: application/json' \
  -d '{
    "first_name": "John",
    "last_name": "Doe",
    "email": "john.doe@example.com",
    "password": "SecurePass123!"
  }'
```

**Login:**
```bash
curl -X POST \
  https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod/auth/login \
  -H 'Content-Type: application/json' \
  -d '{
    "email": "john.doe@example.com",
    "password": "SecurePass123!"
  }'
```

### Protected Endpoint (Authentication Required)

**Get User Profile:**
```bash
curl -X GET \
  https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod/user/profile \
  -H 'Content-Type: application/json' \
  -H 'x-authorization-token: eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...'
```

**Get eBay Integration Status:**
```bash
curl -X GET \
  https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod/integrations/ebay \
  -H 'Content-Type: application/json' \
  -H 'x-authorization-token: eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...'
```

## Best Practices

### 1. Token Management

- **Store tokens securely**: Use secure storage (e.g., httpOnly cookies, secure localStorage with encryption)
- **Handle token expiration**: Implement token refresh logic or redirect to login when receiving 401 responses
- **Never expose tokens**: Don't log tokens or include them in error messages

```typescript
// Token refresh example
async function refreshTokenIfNeeded() {
  const token = localStorage.getItem('idToken');
  if (!token) return null;

  try {
    const decoded = jwtDecode(token);
    const expirationTime = decoded.exp * 1000;
    const now = Date.now();
    
    // Refresh if token expires in less than 5 minutes
    if (expirationTime - now < 5 * 60 * 1000) {
      // Implement your token refresh logic here
      const newToken = await refreshToken();
      localStorage.setItem('idToken', newToken);
      return newToken;
    }
    
    return token;
  } catch (error) {
    // Token invalid, clear it
    localStorage.removeItem('idToken');
    return null;
  }
}
```

### 2. Request Retry Logic

Implement retry logic for transient failures:

```typescript
async function apiRequestWithRetry<T>(
  endpoint: string,
  options: RequestInit = {},
  maxRetries = 3
): Promise<T> {
  let lastError: Error | null = null;

  for (let attempt = 0; attempt < maxRetries; attempt++) {
    try {
      return await apiRequest<T>(endpoint, options);
    } catch (error) {
      lastError = error as Error;
      
      // Don't retry on 4xx errors (client errors)
      if (error instanceof Response && error.status >= 400 && error.status < 500) {
        throw error;
      }

      // Wait before retry (exponential backoff)
      if (attempt < maxRetries - 1) {
        await new Promise(resolve => setTimeout(resolve, Math.pow(2, attempt) * 1000));
      }
    }
  }

  throw lastError || new Error('Request failed after retries');
}
```

### 3. Request/Response Interceptors

Use interceptors to handle common concerns:

```typescript
// Request interceptor - add auth token
function addAuthToken(config: RequestInit): RequestInit {
  const token = getAuthToken();
  return {
    ...config,
    headers: {
      ...config.headers,
      ...(token && { 'x-authorization-token': token }),
    },
  };
}

// Response interceptor - handle errors
function handleResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    if (response.status === 401) {
      // Handle unauthorized
      handleUnauthorized();
    }
    return response.json().then(data => {
      throw new Error(data.data || data.message || 'Request failed');
    });
  }
  return response.json();
}
```

### 4. Type Safety

Define TypeScript interfaces for your API responses:

```typescript
// API Response types
interface ApiResponse<T> {
  success: boolean;
  data: T;
}

interface LoginResponse {
  access_token: string;
  id_token: string;
  refresh_token: string;
  expires_in: number;
  token_type: string;
}

interface UserProfile {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
}

// Typed API functions
async function login(email: string, password: string): Promise<ApiResponse<LoginResponse>> {
  return apiRequest<ApiResponse<LoginResponse>>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  });
}

async function getUserProfile(): Promise<ApiResponse<UserProfile>> {
  return apiRequest<ApiResponse<UserProfile>>('/user/profile', {
    method: 'GET',
  });
}
```

### 5. Environment Configuration

Use environment variables for API base URL:

```typescript
// config.ts
const config = {
  apiBaseUrl: process.env.REACT_APP_API_BASE_URL || 
              'https://your-middleware-api.execute-api.us-east-1.amazonaws.com/prod',
  environment: process.env.NODE_ENV || 'development',
};

export default config;
```

## Troubleshooting

### Common Issues

1. **401 Unauthorized Errors**
   - Verify the token is included in the `x-authorization-token` header
   - Check that the token hasn't expired
   - Ensure the token is valid (not corrupted)

2. **CORS Errors**
   - The middleware handles CORS automatically, but verify the request origin is allowed
   - Check browser console for specific CORS error messages

3. **Network Errors**
   - Verify the middleware endpoint URL is correct
   - Check that the upstream API Gateway is accessible
   - Review CloudWatch logs for middleware errors

4. **502 Bad Gateway**
   - This indicates the upstream API Gateway or Lambda function is having issues
   - Check CloudWatch logs for the upstream Lambda function
   - Verify the upstream API Gateway is properly configured

### Debugging

Enable detailed logging in your frontend:

```typescript
// Enable API request/response logging in development
if (process.env.NODE_ENV === 'development') {
  apiClient.interceptors.request.use((config) => {
    console.log('API Request:', config);
    return config;
  });

  apiClient.interceptors.response.use(
    (response) => {
      console.log('API Response:', response);
      return response;
    },
    (error) => {
      console.error('API Error:', error);
      return Promise.reject(error);
    }
  );
}
```

## Support

For issues or questions:
- Check CloudWatch logs for middleware Lambda function
- Review upstream API Gateway logs
- Verify environment variables are correctly configured
- Ensure the upstream API Gateway endpoint is accessible

