"""CampusFix API 的 OpenAPI 3.0 規格（/api/v1/openapi.json，/api/docs 用它產生互動文件）。"""
from .constants import CATEGORIES, LOCATIONS, STATUSES


def build_spec(server_url):
    report_summary = {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 12},
            "title": {"type": "string", "example": "Projector not working"},
            "location": {"type": "string", "enum": LOCATIONS},
            "category": {"type": "string", "enum": CATEGORIES},
            "status": {"type": "string", "enum": STATUSES},
            "created_at": {"type": "string", "format": "date-time"},
            "updated_at": {"type": "string", "format": "date-time"},
            "url": {"type": "string", "format": "uri"},
            "web_url": {"type": "string", "format": "uri"},
        },
    }
    report_full = {
        "allOf": [
            {"$ref": "#/components/schemas/ReportSummary"},
            {"type": "object", "properties": {
                "description": {"type": "string"},
                "resolution_note": {"type": "string", "nullable": True,
                                    "description": "Only shown when status is Resolved"},
            }},
        ]
    }
    error = {
        "type": "object",
        "properties": {"error": {"type": "object", "properties": {
            "code": {"type": "string", "example": "not_found"},
            "message": {"type": "string"},
            "details": {"type": "object", "additionalProperties": {"type": "string"}},
        }}},
    }

    def q(name, desc, schema=None):
        return {"name": name, "in": "query", "required": False, "description": desc,
                "schema": schema or {"type": "string"}}

    filters = [
        q("q", "Keyword in title or description (case-insensitive)"),
        q("location", "Exact location", {"type": "string", "enum": LOCATIONS}),
        q("status", "Report status", {"type": "string", "enum": STATUSES}),
    ]

    def err(desc):
        return {"description": desc, "content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/Error"}}}}

    id_param = {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}
    secured = [{"ApiKey": []}]

    return {
        "openapi": "3.0.3",
        "info": {
            "title": "CampusFix API",
            "version": "1.0.0",
            "description": (
                "Public API for CampusFix campus repair reports. GET endpoints are open and "
                "CORS-enabled; POST/PATCH need an `X-API-Key` header. "
                "Each client IP is limited to 60 requests per minute (HTTP 429 when exceeded)."
            ),
        },
        "servers": [{"url": server_url}],
        "tags": [{"name": "Reports"}, {"name": "Insights"}],
        "paths": {
            "/api/v1/reports": {
                "get": {
                    "tags": ["Reports"], "summary": "List and search reports (newest first)",
                    "parameters": filters + [
                        q("limit", "Page size (1-100, default 20)", {"type": "integer"}),
                        q("offset", "Items to skip (default 0)", {"type": "integer"}),
                    ],
                    "responses": {
                        "200": {"description": "A page of reports", "content": {"application/json": {
                            "schema": {"type": "object", "properties": {
                                "data": {"type": "array",
                                         "items": {"$ref": "#/components/schemas/ReportSummary"}},
                                "meta": {"type": "object", "properties": {
                                    "total": {"type": "integer"}, "limit": {"type": "integer"},
                                    "offset": {"type": "integer"}}},
                                "links": {"type": "object"},
                            }}}}},
                        "400": err("Invalid query parameter"),
                        "429": err("Rate limit exceeded"),
                    },
                },
                "post": {
                    "tags": ["Reports"], "summary": "Submit a new report", "security": secured,
                    "requestBody": {"required": True, "content": {"application/json": {
                        "schema": {"$ref": "#/components/schemas/NewReport"}}}},
                    "responses": {
                        "201": {"description": "Created", "content": {"application/json": {
                            "schema": {"type": "object", "properties": {
                                "data": {"$ref": "#/components/schemas/Report"}}}}}},
                        "400": err("Body is not JSON"),
                        "401": err("Missing API key"),
                        "403": err("Invalid API key"),
                        "422": err("Validation failed"),
                    },
                },
            },
            "/api/v1/reports/{id}": {
                "get": {
                    "tags": ["Reports"], "summary": "Get one report", "parameters": [id_param],
                    "responses": {
                        "200": {"description": "The report", "content": {"application/json": {
                            "schema": {"type": "object", "properties": {
                                "data": {"$ref": "#/components/schemas/Report"}}}}}},
                        "404": err("Report not found"),
                    },
                },
                "patch": {
                    "tags": ["Reports"], "summary": "Update report status", "security": secured,
                    "parameters": [id_param],
                    "requestBody": {"required": True, "content": {"application/json": {
                        "schema": {"type": "object", "required": ["status"], "properties": {
                            "status": {"type": "string", "enum": STATUSES},
                            "resolution_note": {"type": "string",
                                                "description": "Required when status is Resolved"},
                        }}}}},
                    "responses": {
                        "200": {"description": "Updated report"},
                        "401": err("Missing API key"), "403": err("Invalid API key"),
                        "404": err("Report not found"), "422": err("Validation failed"),
                    },
                },
            },
            "/api/v1/reports.csv": {
                "get": {
                    "tags": ["Reports"], "summary": "Export reports as CSV", "parameters": filters,
                    "responses": {"200": {"description": "CSV file",
                                          "content": {"text/csv": {"schema": {"type": "string"}}}}},
                },
            },
            "/api/v1/stats": {
                "get": {"tags": ["Insights"], "summary": "Counts by status, location and category",
                        "responses": {"200": {"description": "Statistics"}}},
            },
            "/api/v1/meta": {
                "get": {"tags": ["Insights"], "summary": "Allowed locations, categories and statuses",
                        "responses": {"200": {"description": "Fixed lists"}}},
            },
        },
        "components": {
            "securitySchemes": {"ApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"}},
            "schemas": {
                "ReportSummary": report_summary,
                "Report": report_full,
                "NewReport": {
                    "type": "object",
                    "required": ["title", "location", "category", "description"],
                    "properties": {
                        "title": {"type": "string", "example": "Wi-Fi keeps dropping"},
                        "location": {"type": "string", "enum": LOCATIONS, "example": "Library"},
                        "category": {"type": "string", "enum": CATEGORIES, "example": "Wi-Fi/Network"},
                        "description": {"type": "string", "example": "2F reading area, since Monday."},
                    },
                },
                "Error": error,
            },
        },
    }
