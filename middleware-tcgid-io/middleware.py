from fastapi import FastAPI, Request, Response
from mangum import Mangum
import httpx
import os
import logging
import json

logger = logging.getLogger()
logger.setLevel(logging.INFO)

UPSTREAM_API = "https://9ko4cy8lmk.execute-api.us-east-1.amazonaws.com/prod"

app = FastAPI()

def get_cors_headers() -> dict:

    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, PATCH, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Requested-With, x-authorization-token",
        "Access-Control-Max-Age": "3600",
    }

@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
async def proxy(path: str, request: Request):

    if request.method == "OPTIONS":
        logger.info(f"Handling OPTIONS preflight for path: /{path}")
        return Response(
            content="",
            status_code=200,
            headers=get_cors_headers(),
        )
    
    request_body = await request.body()
    logger.info(f"Lambda invoked - Method: {request.method}, Path: /api/{path}")
    logger.info(f"Query params: {dict(request.query_params)}")
    logger.info(f"Headers: {dict(request.headers)}")
    if request_body:
        try:
            body_str = request_body.decode('utf-8')
            logger.info(f"Request body: {body_str}")
        except:
            logger.info(f"Request body: <binary or non-utf8 content, length: {len(request_body)}>")

    try:
        upstream_url = f"{UPSTREAM_API}/{path}"
        logger.info(f"Forwarding request to upstream: {upstream_url}")
        
        
        upstream_headers = {
            "x-api-key": os.environ["INTERNAL_API_KEY"],
            "content-type": request.headers.get("content-type", ""),
        }
        
        auth_token = request.headers.get("x-authorization-token") or request.headers.get("X-Authorization-Token")
        if auth_token:
            upstream_headers["x-authorization-token"] = auth_token
            logger.info("Forwarding x-authorization-token header to upstream")
        
        async with httpx.AsyncClient(follow_redirects=False) as client:
            upstream_resp = await client.request(
                method=request.method,
                url=upstream_url,
                params=dict(request.query_params),
                content=request_body,
                headers=upstream_headers,
            )
        
        logger.info(f"Upstream response status: {upstream_resp.status_code}")
        content_type = upstream_resp.headers.get("content-type", "application/json")
        try:
            logger.info(f"Upstream response body: {upstream_resp.text}")
        except Exception:
            logger.info(f"Upstream response body: <non-text/binary, length={len(upstream_resp.content)}>")

        response_headers = get_cors_headers()
        for header_name, header_value in upstream_resp.headers.items():
            lname = header_name.lower()
            if lname in ("location", "set-cookie"):
                response_headers[header_name] = header_value
        return Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
            media_type=content_type,
            headers=response_headers,
        )
    except Exception as e:
        logger.error(f"Error processing request: {str(e)}", exc_info=True)
        raise

_mangum_handler = Mangum(app)

def handler(event, context):
    """Lambda entrypoint - logs raw event/context and delegates to Mangum."""
    logger.info(f"Lambda event received: {json.dumps(event)}")
    logger.info(
        "Lambda context: function_name=%s, request_id=%s",
        getattr(context, "function_name", "N/A"),
        getattr(context, "aws_request_id", "N/A"),
    )
    return _mangum_handler(event, context)