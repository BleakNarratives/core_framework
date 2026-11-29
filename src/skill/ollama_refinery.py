#!/usr/bin/env python3
"""
Whorl Local Refinery Engine
Bridge local Ollama instances with Whorl skill management and pipeline sanitization.
"""

import json
import urllib.request
import urllib.error

class OllamaRefinery:
    def __init__(self, base_url="http://localhost:11434"):
        self.base_url = base_url

    def query_model(self, model_name: str, prompt: str, system_prompt: str = "", temperature: float = 0.7) -> str:
        url = f"{self.base_url}/api/generate"
        payload = {
            "model": model_name,
            "prompt": prompt,
            "system": system_prompt,
            "stream": False,
            "options": {
                "temperature": temperature
            }
        }
        
        data = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
        
        try:
            with urllib.request.urlopen(req) as response:
                res = json.loads(response.read().decode('utf-8'))
                return res.get("response", "")
        except urllib.error.URLError as e:
            return f"[Refinery Error] Failed to reach local model engine: {e}"

if __name__ == "__main__":
    refinery = OllamaRefinery()
    print("[+] Whorl Refinery Engine initialized.")
