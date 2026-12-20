import os
import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "openfish.app:create_app",
        factory=True,
        host=os.environ.get("OPENFISH_HOST", "127.0.0.1"),
        port=int(os.environ.get("OPENFISH_PORT", "8787")),
        workers=1,
        access_log=False,
        proxy_headers=False,
    )
