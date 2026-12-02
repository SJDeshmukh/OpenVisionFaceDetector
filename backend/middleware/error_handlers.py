import logging
from flask import jsonify
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from db_factory import PostgresPoolTimeoutError, PostgresUnavailableError
from services.transaction_safety_service import is_retryable_transaction_error

logger = logging.getLogger(__name__)

def register_error_handlers(app):
    def transaction_busy_response():
        response = jsonify({
            "error": "This information is being updated by another request. Please try again in a moment.",
            "code": "DATABASE_TRANSACTION_BUSY",
            "retryable": True,
        })
        response.headers["Retry-After"] = "1"
        return response, 503

    @app.errorhandler(PostgresUnavailableError)
    @app.errorhandler(PostgresPoolTimeoutError)
    def handle_postgres_unavailable(e):
        pool_busy = isinstance(e, PostgresPoolTimeoutError)
        code = "DATABASE_BUSY" if pool_busy else "DATABASE_UNAVAILABLE"
        logger.warning("Database request is retryable: %s", code)
        response = jsonify({
            "error": "The database is temporarily unavailable. Please retry.",
            "code": code,
            "retryable": True,
        })
        response.headers["Retry-After"] = "1"
        return response, 503

    @app.errorhandler(ValidationError)
    def handle_pydantic_validation_error(e):
        logger.warning(f"Validation error: {e.errors()}")
        return jsonify({
            "error": "Validation Error",
            "details": e.errors(),
            "code": "VALIDATION_ERROR"
        }), 400

    @app.errorhandler(SQLAlchemyError)
    def handle_database_error(e):
        if is_retryable_transaction_error(e):
            logger.warning("Retryable database transaction contention: %s", type(e).__name__)
            return transaction_busy_response()
        logger.error(f"Database error: {str(e)}")
        return jsonify({
            "error": "Database error occurred",
            "code": "DATABASE_ERROR"
        }), 500

    @app.errorhandler(404)
    def handle_not_found(e):
        return jsonify({
            "error": "Resource not found",
            "code": "NOT_FOUND"
        }), 404

    @app.errorhandler(403)
    def handle_forbidden(e):
        return jsonify({
            "error": "Access forbidden",
            "code": "FORBIDDEN"
        }), 403

    from werkzeug.exceptions import HTTPException

    @app.errorhandler(HTTPException)
    def handle_http_exception(e):
        return jsonify({
            "error": e.description,
            "code": getattr(e, "name", "HTTP_ERROR").upper().replace(" ", "_")
        }), e.code

    @app.errorhandler(Exception)
    def handle_generic_exception(e):
        if is_retryable_transaction_error(e):
            logger.warning("Retryable database transaction contention: %s", type(e).__name__)
            return transaction_busy_response()
        logger.exception(f"Unhandled exception: {str(e)}")
        return jsonify({
            "error": "An internal server error occurred",
            "code": "INTERNAL_SERVER_ERROR"
        }), 500
