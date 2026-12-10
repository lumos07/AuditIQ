"""List the text generation models visible to a Gemini Developer API key."""

import os

from dotenv import load_dotenv
from google import genai


def main() -> None:
    load_dotenv()
    with genai.Client(api_key=os.environ["GEMINI_API_KEY"], vertexai=False) as client:
        for model in client.models.list():
            if "generateContent" in (model.supported_actions or []):
                print(model.name)


if __name__ == "__main__":
    main()
