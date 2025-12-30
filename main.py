import base64
import json
import os
import requests
from requests.auth import HTTPBasicAuth
import functions_framework

from google.oauth2 import service_account
from googleapiclient.discovery import build
from google.cloud import secretmanager
import vertexai
from vertexai.generative_models import GenerativeModel

# змініть id вашого Google Cloud проекту
PROJECT_ID = os.environ.get('GCP_PROJECT_ID', 'your-actual-project-id')
REGION = 'europe-west1' 

# назви мають бути такими самими як в sicret manager Google Cloud
SECRET_JIRA_URL = "jira-url"
SECRET_JIRA_EMAIL = "jira-email"
SECRET_JIRA_TOKEN = "jira-api-token"
SECRET_SA_KEY = "sa-json-key"
JIRA_PROJECT_KEY = "SEC"

secrets_client = secretmanager.SecretManagerServiceClient()

def access_secret(secret_id):
    """Отримує значення секрету з Secret Manager."""
    name = f"projects/{PROJECT_ID}/secrets/{secret_id}/versions/latest"
    try:
        response = secrets_client.access_secret_version(request={"name": name})
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        print(f"Error accessing secret {secret_id}: {e}")
        raise

try:
    JIRA_URL = access_secret(SECRET_JIRA_URL)
    JIRA_EMAIL = access_secret(SECRET_JIRA_EMAIL)
    JIRA_TOKEN = access_secret(SECRET_JIRA_TOKEN)
    
    sa_json_string = access_secret(SECRET_SA_KEY)
    SA_INFO = json.loads(sa_json_string)
    
    vertexai.init(project=PROJECT_ID, location=REGION)
    model = GenerativeModel("gemini-2.0-flash")
    
except Exception as e:
    print(f"Critical error loading configuration: {e}")

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']

def get_gmail_service(user_email):
    creds = service_account.Credentials.from_service_account_info(
        SA_INFO, scopes=SCOPES
    ).with_subject(user_email)
    
    return build('gmail', 'v1', credentials=creds)

def get_email_content(service, message_id):
    try:
        msg = service.users().messages().get(userId='me', id=message_id, format='full').execute()
        payload = msg.get('payload', {})
        parts = payload.get('parts', [])
        data = None
        
        if 'body' in payload and payload['body'].get('data'):
            data = payload['body']['data']
        else:
            for part in parts:
                if part.get('mimeType') == 'text/plain':
                    data = part['body'].get('data')
                    break
        
        if data:
            return base64.urlsafe_b64decode(data).decode('utf-8')
    except Exception as e:
        print(f"Error reading email {message_id}: {e}")
    return None

def create_jira_issue(summary, description, reporter_email):
    api_endpoint = f"{JIRA_URL}/rest/api/2/issue"
    
    auth = HTTPBasicAuth(JIRA_EMAIL, JIRA_TOKEN)
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json"
    }
    
    payload = {
        "fields": {
            "project": {"key": JIRA_PROJECT_KEY},
            "summary": summary[:254],
            "description": description,
            "issuetype": {"name": "Task"},
            "labels": ["security-audit", "auto-generated"] 
        }
    }

    try:
        response = requests.post(api_endpoint, json=payload, headers=headers, auth=auth)
        response.raise_for_status()
        print(f"Jira issue created: {response.json().get('key')}")
        return True
    except requests.exceptions.RequestException as e:
        print(f"Failed to create Jira issue: {e}")
        if response is not None:
             print(response.text)
        return False

@functions_framework.http
def analyze_emails(request):
    """Точка входу."""
    
    # змінити на адреси в яких шукати вміст
    target_users = ['ceo@company.com', 'finance@company.com']
    
    processed_count = 0
    
    for user in target_users:
        print(f"Processing user: {user}")
        try:
            service = get_gmail_service(user)
            
            # фільтр: листи за добу приклади - листи з вкладеннями: newer_than:1d has:attachment, за ключовими словами в темі: newer_than:1d subject:(угода OR рахунок OR confidental), виключити листи від внутрішніх розсилок: newer_than:1d -from:newsletter@company.com
            query = 'newer_than:1d'
            
            results = service.users().messages().list(userId='me', q=query).execute()
            messages = results.get('messages', [])
            
            if not messages:
                print(f"No emails for {user}")
                continue

            for message in messages:
                content = get_email_content(service, message['id'])
                if not content:
                    continue
                
                # Prompt Engineering
                prompt = f"""
                Проаналізуйте цей корпоративний електронний лист.
                1. Визначте ризики фішингу або витоку конфіденційних даних.
                2. Підсумуйте запит.
                3. Якщо це безпечно і є рутинною процедурою, виведіть ТІЛЬКИ: «IGNORE» (ІГНОРУВАТИ).
                
                Email text:
                {content[:2000]} 
                """
                
                ai_response = model.generate_content(prompt)
                ai_text = ai_response.text.strip()

                if "IGNORE" in ai_text:
                    continue
                
                jira_summary = f"Security Alert: Email for {user}"
                jira_desc = f"**User:** {user}\n**Analysis:**\n{ai_text}\n\n**Snippet:**\n{content[:500]}..."
                
                create_jira_issue(jira_summary, jira_desc, user)
                processed_count += 1
                
        except Exception as e:
            print(f"Error processing user {user}: {e}")

    return f"Done. Created {processed_count} tickets."