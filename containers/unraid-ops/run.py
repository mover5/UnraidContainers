import logging
import os

import uvicorn

from app.config import Settings
from app.web import create_app

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

if __name__ == "__main__":
    settings = Settings()
    uvicorn.run(create_app(settings), host="0.0.0.0", port=settings.port, log_level="warning",
                proxy_headers=False,
                # MCP clients hold streams open; without a limit uvicorn waits for them until Docker kills it.
                timeout_graceful_shutdown=5)
