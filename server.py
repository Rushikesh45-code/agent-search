"""Start the engine: python server.py --port 8787"""

import argparse

import uvicorn

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8787)
    uvicorn.run("app.main:app", host="127.0.0.1", port=parser.parse_args().port)
