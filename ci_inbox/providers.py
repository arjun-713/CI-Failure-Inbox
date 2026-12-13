"""Stateless structured model calls. Only an explicit OpenAI selection uses the cloud."""
import json
import os
from urllib.request import Request, urlopen

from agents import Ollama, chat_messages


class LlamaCpp:
    mode = "llama.cpp"

    def __init__(self, model):
        self.model = model

    def __call__(self, instruction, data, schema):
        body = {
            "model": self.model,
            "messages": chat_messages(instruction, data),
            "response_format": {"type": "json_object", "schema": schema},
            "temperature": 0,
            "seed": 42,
            "max_tokens": 128,
        }
        request = Request("http://127.0.0.1:9931/v1/chat/completions",
                          data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=25) as response:
            choices = json.load(response)["choices"]
        if not choices:
            raise ValueError("llama.cpp returned no completion choices")
        return json.loads(choices[0]["message"]["content"])


class OpenAI:
    mode = "openai"

    def __init__(self, model):
        self.model = model
        self.key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not self.key:
            raise ValueError("Set OPENAI_API_KEY to use --openai-model")

    def __call__(self, instruction, data, schema):
        body = {
            "model": self.model,
            "store": False,
            "input": chat_messages(instruction, data),
            "text": {"format": {"type": "json_schema", "name": "ci_analysis",
                                "strict": True, "schema": schema}},
            "max_output_tokens": 2048,
        }
        if self.model == "gpt-6-luna":
            body["reasoning"] = {"effort": "low"}
        request = Request("https://api.openai.com/v1/responses",
                          data=json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + self.key,
                                   "Content-Type": "application/json"})
        with urlopen(request, timeout=45) as response:
            result = json.load(response)
        if result["status"] != "completed":
            raise ValueError("Incomplete model response")
        for item in result["output"]:
            if item["type"] == "message":
                for part in item["content"]:
                    if part["type"] == "output_text":
                        return json.loads(part["text"])
        raise ValueError("Missing structured output")


def add_model_options(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ollama-model", help="Local Ollama model on port 11434")
    group.add_argument("--llama-model", help="Local llama.cpp model on port 9931")
    group.add_argument("--openai-model", help="Send log excerpts to OpenAI using OPENAI_API_KEY")


def model_from_args(args, parser):
    try:
        for name, provider in ((args.ollama_model, Ollama), (args.llama_model, LlamaCpp),
                               (args.openai_model, OpenAI)):
            if name is not None:
                if not name.strip():
                    parser.error("Model name cannot be empty")
                return provider(name.strip())
    except ValueError as error:
        parser.error(str(error))
    return None
