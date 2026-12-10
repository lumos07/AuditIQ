import asyncio
from pipeline import Pipeline
from pprint import pprint
import sys

async def main():
    p = Pipeline()
    file_path = "OD435105401090236100.pdf"
    print(f"Testing with {file_path}")
    res = await p.process(file_path, "test.pdf")
    pprint(res)

asyncio.run(main())
