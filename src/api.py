from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
import os
import json
from dotenv import load_dotenv

# Load config
load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

# Initialize FastAPI
app = FastAPI(title="AI Helm Automator Engine", description="Enterprise API for Kubernetes compliance")

# --- Schemas ---
class AIFixResponse(BaseModel):
    patch: dict = Field(
        description="A dictionary mapping ONLY the missing top-level keys to their new default values. Do not include existing fields or return an empty dictionary."
    )
    reasoning: str

class AnalyzeRequest(BaseModel):
    yaml_content: str
    schema_content: str
    model_name: str = "gemini-2.5-flash"

# --- Endpoints ---
@app.post("/api/analyze")
async def analyze_helm(request: AnalyzeRequest):
    """Takes a messy YAML and a Schema, returns the AI-generated patch."""
    try:
        schema_json = json.dumps(AIFixResponse.model_json_schema(), indent=2)
        
        prompt = f"""
        You are a Senior DevOps Engineer. 
        1. Compare the YAML to the Schema.
        2. Identify missing fields.
        3. Generate a CLEAN dictionary to patch the missing fields.
        
        CRITICAL RULES:
        - You MUST invent sensible default values if they are missing (e.g., cpu: "200m").
        - Return the raw dictionary structure to be merged.
        - You MUST return a valid JSON object matching this JSON Schema explicitly:
        {schema_json}
        
        YAML: {request.yaml_content}
        Schema: {request.schema_content}
        """
        
        response = client.models.generate_content(
            model=request.model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
            ),
        )
        # Validate the raw output strictly through Pydantic!
        parsed_response = AIFixResponse.model_validate_json(response.text)
        return parsed_response.model_dump()
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
