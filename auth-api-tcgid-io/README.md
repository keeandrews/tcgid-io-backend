# Auth API Lambda Function

This AWS Lambda function provides authentication endpoints for user registration, email verification, login, and password reset functionality using AWS Cognito.

## Overview

The Auth API handles the complete user authentication lifecycle:
- User registration (signup)
- Email verification
- User login with token generation
- Password reset flow (forgot password + reset password)

All endpoints return responses in a consistent format with CORS headers enabled for frontend integration.

## Architecture

The Lambda function uses:
- **AWS Cognito** for user authentication and management
- **AWS Secrets Manager** for secure storage of Cognito Client ID
- **Custom APIError exception** for consistent error handling
- **APISecrets class** to load and manage secrets from Secrets Manager

## Environment Variables

The Lambda function requires the following environment variables:

- `APP_REGION`: AWS region where Cognito and Secrets Manager are located (e.g., `us-east-1`)
- `SECRETS`: Name of the AWS Secrets Manager secret containing:
  - `CLIENT_ID`: AWS Cognito User Pool Client ID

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
- `201`: Created (for signup)
- `400`: Bad Request (validation errors, invalid codes, etc.)
- `401`: Unauthorized (invalid credentials)
- `403`: Forbidden (user not confirmed)
- `404`: Not Found (user not found)
- `429`: Too Many Requests (rate limiting)
- `500`: Internal Server Error

All responses include CORS headers:
- `Access-Control-Allow-Origin: *`
- `Access-Control-Allow-Methods: GET, POST, PUT, DELETE, OPTIONS`
- `Access-Control-Allow-Headers: Content-Type, Authorization, X-Requested-With`

## Endpoints

### CORS Preflight (OPTIONS)

The Lambda automatically handles OPTIONS requests for CORS preflight. All endpoints support CORS with the following headers:
- `Access-Control-Allow-Origin: *`
- `Access-Control-Allow-Methods: GET, POST, PUT, DELETE, OPTIONS`
- `Access-Control-Allow-Headers: Content-Type, Authorization, X-Requested-With`
- `Access-Control-Max-Age: 3600`

**Endpoint:** `OPTIONS /*`

**Response (200):**
Returns empty body with CORS headers.

---

### 1. Sign Up

Creates a new user account in AWS Cognito.

**Endpoint:** `POST /auth/signup`

**Request Body:**
```json
{
  "first_name": "John",
  "last_name": "Doe",
  "email": "john.doe@example.com",
  "password": "SecurePass123!"
}
```

**Request Headers:**
```
Content-Type: application/json
```

**Success Response (201):**
```json
{
  "success": true,
  "data": {
    "user_sub": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "user_confirmed": false,
    "code_delivery_details": {
      "destination": "j***@e***.com",
      "delivery_medium": "EMAIL",
      "attribute_name": "email"
    }
  }
}
```

**Error Responses:**

*User Already Exists (400):*
```json
{
  "success": false,
  "data": "User already exists"
}
```

*Invalid Password (400):*
```json
{
  "success": false,
  "data": "Invalid password: Password did not conform with policy: Password must have uppercase characters"
}
```

**Frontend Integration Notes:**
- After successful signup, the user will receive a verification code via email
- Store the `user_sub` if needed for tracking
- The `code_delivery_details` shows where the verification code was sent
- Prompt the user to verify their email before allowing login

---

### 2. Verify Email

Verifies a user's email address using the verification code sent during signup.

**Endpoint:** `POST /auth/verify`

**Request Body:**
```json
{
  "email": "john.doe@example.com",
  "code": "123456"
}
```

**Request Headers:**
```
Content-Type: application/json
```

**Success Response (200):**
```json
{
  "success": true,
  "data": {
    "message": "Email verified successfully",
    "email": "john.doe@example.com"
  }
}
```

**Error Responses:**

*Invalid Verification Code (400):*
```json
{
  "success": false,
  "data": "Invalid verification code"
}
```

*Expired Code (400):*
```json
{
  "success": false,
  "data": "Verification code has expired"
}
```

*User Not Found (404):*
```json
{
  "success": false,
  "data": "User not found"
}
```

*User Already Confirmed (400):*
```json
{
  "success": false,
  "data": "User cannot be confirmed. Current status is CONFIRMED"
}
```

**Frontend Integration Notes:**
- After successful verification, the user can proceed to login
- Handle expired codes by allowing users to request a new verification code
- Display clear error messages to guide users

---

### 3. Login

Authenticates a user and returns JWT tokens for API access. Uses AWS Cognito's `USER_PASSWORD_AUTH` flow.

**Endpoint:** `POST /auth/login`

**Request Body:**
```json
{
  "email": "john.doe@example.com",
  "password": "SecurePass123!"
}
```

**Request Headers:**
```
Content-Type: application/json
```

**Success Response (200):**
```json
{
  "success": true,
  "data": {
    "access_token": "eyJraWQiOiJcL0t...",
    "id_token": "eyJraWQiOiJcL0t...",
    "refresh_token": "eyJjdHkiOiJKV1QiLCJlbmMiOiJBMjU2R0NNIi...",
    "expires_in": 3600,
    "token_type": "Bearer"
  }
}
```

**Error Responses:**

*User Not Confirmed (403):*
```json
{
  "success": false,
  "data": "User is not confirmed. Please verify your email before logging in."
}
```

*Invalid Credentials (401):*
```json
{
  "success": false,
  "data": "Incorrect email or password"
}
```

*Unsupported Auth Challenge (400):*
```json
{
  "success": false,
  "data": "Unsupported auth challenge: <challenge_name>"
}
```

**Frontend Integration Notes:**
- Store tokens securely (use httpOnly cookies or secure storage)
- The `access_token` should be included in the `Authorization` header for authenticated API requests: `Authorization: Bearer <access_token>`
- The `id_token` contains user identity information (can be decoded as JWT)
- Use the `refresh_token` to obtain new access tokens when they expire
- Token expiration time is in seconds (`expires_in: 3600` = 1 hour)
- Handle the "User not confirmed" error by redirecting to email verification

---

### 4. Forgot Password

Initiates a password reset flow by sending a reset code to the user's email.

**Endpoint:** `POST /auth/forgot-password`

**Request Body:**
```json
{
  "email": "john.doe@example.com"
}
```

**Request Headers:**
```
Content-Type: application/json
```

**Success Response (200):**
```json
{
  "success": true,
  "data": {
    "message": "Password reset code sent",
    "code_delivery_details": {
      "destination": "j***@e***.com",
      "delivery_medium": "EMAIL",
      "attribute_name": "email"
    }
  }
}
```

**Error Responses:**

*User Not Confirmed (403):*
```json
{
  "success": false,
  "data": "User is not confirmed. Please verify your email before resetting the password."
}
```

*Too Many Requests (429):*
```json
{
  "success": false,
  "data": "Too many password reset attempts. Please try again later."
}
```

**Note:** For security reasons, if the user doesn't exist, the API still returns a success response (200) with a generic message to prevent email enumeration:

```json
{
  "success": true,
  "data": "If an account with that email exists, a reset code has been sent."
}
```

**Frontend Integration Notes:**
- Always show a success message regardless of whether the email exists (for security)
- The reset code will be sent to the user's email
- Display the `code_delivery_details` to inform users where the code was sent
- Implement rate limiting on the frontend to prevent abuse
- After this request, prompt the user to enter the reset code and new password

---

### 5. Reset Password

Confirms the password reset using the code sent to the user's email.

**Endpoint:** `POST /auth/reset-password`

**Request Body:**
```json
{
  "email": "john.doe@example.com",
  "code": "123456",
  "password": "NewSecurePass123!"
}
```

**Request Headers:**
```
Content-Type: application/json
```

**Success Response (200):**
```json
{
  "success": true,
  "data": {
    "message": "Password has been reset successfully",
    "email": "john.doe@example.com"
  }
}
```

**Error Responses:**

*Invalid Reset Code (400):*
```json
{
  "success": false,
  "data": "Invalid reset code"
}
```

*Expired Code (400):*
```json
{
  "success": false,
  "data": "Reset code has expired"
}
```

*Invalid Password (400):*
```json
{
  "success": false,
  "data": "Invalid password: Password did not conform with policy: Password must have uppercase characters"
}
```

*Invalid Reset Request (400):*
```json
{
  "success": false,
  "data": "Invalid reset request"
}
```

**Frontend Integration Notes:**
- After successful password reset, redirect the user to the login page
- Validate the new password on the frontend before sending the request (check length, complexity, etc.)
- Handle expired codes by allowing users to request a new reset code
- Display clear error messages for invalid codes

---

## Complete Authentication Flow Examples

### New User Registration Flow

1. **Sign Up:**
```bash
POST /auth/signup
{
  "first_name": "John",
  "last_name": "Doe",
  "email": "john.doe@example.com",
  "password": "SecurePass123!"
}
```

2. **Verify Email:**
```bash
POST /auth/verify
{
  "email": "john.doe@example.com",
  "code": "123456"
}
```

3. **Login:**
```bash
POST /auth/login
{
  "email": "john.doe@example.com",
  "password": "SecurePass123!"
}
```

### Password Reset Flow

1. **Request Password Reset:**
```bash
POST /auth/forgot-password
{
  "email": "john.doe@example.com"
}
```

2. **Reset Password:**
```bash
POST /auth/reset-password
{
  "email": "john.doe@example.com",
  "code": "123456",
  "password": "NewSecurePass123!"
}
```

3. **Login with New Password:**
```bash
POST /auth/login
{
  "email": "john.doe@example.com",
  "password": "NewSecurePass123!"
}
```

## Frontend Integration Guide

### Making Authenticated Requests

After login, include the access token in subsequent API requests:

```javascript
// Example using fetch
const response = await fetch('https://api.example.com/protected-endpoint', {
  method: 'GET',
  headers: {
    'Authorization': `Bearer ${accessToken}`,
    'Content-Type': 'application/json'
  }
});
```

### Token Management

1. **Store tokens securely:**
   - Use `localStorage` or `sessionStorage` for web apps (be aware of XSS risks)
   - Use secure, httpOnly cookies for better security
   - For mobile apps, use secure storage mechanisms

2. **Handle token expiration:**
   - Monitor the `expires_in` value (typically 3600 seconds)
   - Use the `refresh_token` to obtain new access tokens before expiration
   - Implement automatic token refresh logic

3. **Error handling:**
   - If a request returns 401, the token may be expired or invalid
   - Redirect to login page or attempt token refresh

### CORS Preflight Requests

The API automatically handles OPTIONS requests for CORS preflight. No action needed from the frontend.

## Implementation Details

### Error Handling

The Lambda uses a custom `APIError` exception class that standardizes error responses:
- `status_code`: HTTP status code to return
- `message`: Error message (string or dict)
- `success`: Boolean flag (always `False` for errors)

All Cognito exceptions are caught and converted to `APIError` instances with appropriate status codes and user-friendly messages.

### Secrets Management

The `APISecrets` class loads secrets from AWS Secrets Manager at Lambda initialization. This ensures:
- Secrets are cached across invocations (within the same container)
- No secrets are stored in environment variables
- Centralized secret management

### Request Routing

The Lambda handler routes requests based on:
- `event.path`: The API Gateway path (e.g., `/auth/login`)
- `event.httpMethod`: The HTTP method (e.g., `POST`)

Unmatched routes return the event object (useful for debugging during development).

## Error Handling Best Practices

1. **Always check the `success` field** in the response before processing data
2. **Handle specific error cases:**
   - `403`: User not confirmed → redirect to verification
   - `401`: Invalid credentials → show error message
   - `400`: Validation errors → display specific error messages
   - `429`: Rate limiting → show message and disable button temporarily
3. **Implement retry logic** for transient errors (500)
4. **Validate input** on the frontend before sending requests
5. **Show user-friendly messages** based on error responses

## Security Considerations

1. **Password Requirements:** Ensure passwords meet Cognito's password policy (typically: uppercase, lowercase, numbers, special characters, minimum length)
2. **Rate Limiting:** Implement frontend rate limiting to prevent abuse
3. **Token Security:** Never expose tokens in URLs or logs
4. **HTTPS Only:** Always use HTTPS in production
5. **Email Verification:** Require email verification before allowing login

## Testing

You can test the endpoints using curl, Postman, or any HTTP client:

```bash
# Sign Up
curl -X POST https://api.example.com/auth/signup \
  -H "Content-Type: application/json" \
  -d '{
    "first_name": "John",
    "last_name": "Doe",
    "email": "john.doe@example.com",
    "password": "SecurePass123!"
  }'

# Login
curl -X POST https://api.example.com/auth/login \
  -H "Content-Type: application/json" \
  -d '{
    "email": "john.doe@example.com",
    "password": "SecurePass123!"
  }'
```

## Support

For issues or questions, please refer to the main project documentation or contact the development team.

