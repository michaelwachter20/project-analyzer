"""Project Analyzer's connector for Claude and other AI apps (MCP on stdin and stdout): analyzer/connector.py.
`python analyze.py claude` adds it to Claude."""

import sys

from analyzer.connector import serve

if __name__ == "__main__":
    sys.exit(serve())
