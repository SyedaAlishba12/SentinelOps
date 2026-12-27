import uvicorn

from supervisor.config import APPROVAL_API_PORT


if __name__ == "__main__":
    uvicorn.run(
        "supervisor.approval_api:app",
        host="127.0.0.1",
        port=APPROVAL_API_PORT,
        reload=False,
    )