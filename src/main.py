import os
import json
import yaml
import subprocess
import google.generativeai as genai
from dotenv import load_dotenv

load_dotenv()
genai.configure(api_key=os.getenv("GEMINI_API_KEY"))

def validate_helm(folder_path):
    """Runs 'helm lint' to prove the configuration is valid."""
    print(f"🕵️  Running safety checks on {folder_path}...")
    try:
        # Run the official Helm Lint command
        result = subprocess.run(
            ["helm", "lint", folder_path],
            capture_output=True,
            text=True
        )
        if result.returncode == 0:
            print("✅ Safety Check Passed: Configuration is valid!")
            return True
        else:
            print(f"❌ Safety Check Failed:\n{result.stderr}")
            return False
    except FileNotFoundError:
        print("⚠️  Warning: Helm is not installed. Skipping validation.")
        return True

def get_ai_fix(yaml_content, schema_content):
    """Asks Gemini to generate the missing configuration."""
    model = genai.GenerativeModel('gemini-1.5-flash')
    
    prompt = f"""
    You are a Kubernetes Expert.
    The 'values.yaml' file below is missing required fields defined in 'schema.json'.
    
    1. Identify missing fields.
    2. Generate a JSON patch to fix them.
    3. Use standard defaults (CPU: 100m, Memory: 128Mi).
    
    Current YAML:
    {yaml_content}

    Schema:
    {schema_content}

    Return ONLY raw JSON. No markdown.
    """
    
    response = model.generate_content(prompt)
    clean_text = response.text.replace("```json", "").replace("```", "").strip()
    return json.loads(clean_text)

def update_yaml(file_path, new_data):
    with open(file_path, 'r') as f:
        current = yaml.safe_load(f) or {}

    def merge(a, b):
        for key, value in b.items():
            if isinstance(value, dict):
                a.setdefault(key, {})
                merge(a[key], value)
            else:
                a[key] = value
        return a

    updated = merge(current, new_data)
    
    with open(file_path, 'w') as f:
        yaml.dump(updated, f, default_flow_style=False)

def main():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data_dir = os.path.join(base_dir, 'data')
    
    # 1. Read
    y_path = os.path.join(data_dir, 'values.yaml')
    s_path = os.path.join(data_dir, 'schema.json')
    
    print("🤖 AI Agent Activated...")
    fix = get_ai_fix(open(y_path).read(), open(s_path).read())
    
    # 2. Apply Fix
    print(f"🛠️  Applying fix: {fix}")
    update_yaml(y_path, fix)
    
    # 3. Validate (The "Enterprise" Step)
    validate_helm(data_dir)

if __name__ == "__main__":
    main()