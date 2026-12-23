#!/usr/bin/env python3
"""Part 2: knowledge base for the Amazon Connect AI agent (SecureLife demo).

Steps
  python3 kb_setup.py bucket  --prefix SecureLife-AiAgent- --region us-west-2
      Creates a private S3 bucket and a KMS key for the knowledge base,
      lets Amazon Connect (AppIntegrations) read the bucket, uploads kb-docs/.
  python3 kb_setup.py kb      --prefix ... --region ... --assistant-name <AI agent domain>
      Connects the bucket as a knowledge base and links it to the AI agent domain.
  python3 kb_setup.py status  --prefix ... --region ... --assistant-name <AI agent domain>
      Shows whether the documents have been imported.
  python3 kb_setup.py upload  --prefix ... --region ...
      Uploads kb-docs/ again after you edit a document.
  python3 kb_setup.py prompt  --prefix ... --region ... --assistant-name <AI agent domain>
      Puts ai-agent/orchestration-prompt.yaml into the existing AI prompt
      (<prefix>Prompt) and publishes a new version.
  python3 kb_setup.py cleanup --prefix ... --region ... [--yes]
      Empties and deletes the bucket and schedules the KMS key for deletion.

Run in AWS CloudShell. The OTP stack and Part 1 resources are not changed.
"""
import argparse, json, os, sys, glob
import boto3
from botocore.exceptions import ClientError

HERE = os.path.dirname(os.path.abspath(__file__))


def names(args):
    acct = boto3.client("sts").get_caller_identity()["Account"]
    bucket = f"{args.prefix.lower().rstrip('-')}-kb-{acct}-{args.region}"
    alias = f"alias/{args.prefix}KbKey"
    return acct, bucket, alias


def ensure_key(args, acct, alias):
    kms = boto3.client("kms", region_name=args.region)
    try:
        kid = kms.describe_key(KeyId=alias)["KeyMetadata"]["KeyId"]
        print(f"  KMS key exists: {alias}")
    except ClientError:
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {"Sid": "AccountAdmin", "Effect": "Allow",
                 "Principal": {"AWS": f"arn:aws:iam::{acct}:root"},
                 "Action": "kms:*", "Resource": "*"},
                {"Sid": "ConnectKnowledgeBase", "Effect": "Allow",
                 "Principal": {"Service": ["app-integrations.amazonaws.com", "wisdom.amazonaws.com"]},
                 "Action": ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey", "kms:CreateGrant"],
                 "Resource": "*"},
            ],
        }
        kid = kms.create_key(Description=f"{args.prefix} knowledge base key",
                             Policy=json.dumps(policy))["KeyMetadata"]["KeyId"]
        kms.create_alias(AliasName=alias, TargetKeyId=kid)
        print(f"  KMS key created: {alias}")
    return kid


def ensure_bucket(args, acct, bucket):
    s3 = boto3.client("s3", region_name=args.region)
    try:
        s3.head_bucket(Bucket=bucket)
        print(f"  Bucket exists: {bucket}")
    except ClientError:
        kw = {} if args.region == "us-east-1" else {
            "CreateBucketConfiguration": {"LocationConstraint": args.region}}
        s3.create_bucket(Bucket=bucket, **kw)
        print(f"  Bucket created: {bucket}")
    s3.put_public_access_block(Bucket=bucket, PublicAccessBlockConfiguration={
        "BlockPublicAcls": True, "IgnorePublicAcls": True,
        "BlockPublicPolicy": True, "RestrictPublicBuckets": True})
    policy = {
        "Version": "2012-10-17",
        "Statement": [{
            "Sid": "ConnectAppIntegrationsRead", "Effect": "Allow",
            "Principal": {"Service": "app-integrations.amazonaws.com"},
            "Action": ["s3:ListBucket", "s3:GetObject", "s3:GetBucketLocation"],
            "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"],
            "Condition": {"StringEquals": {"aws:SourceAccount": acct}},
        }],
    }
    s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))
    print("  Bucket policy set (Amazon Connect can read, public access blocked)")


def upload(args, bucket):
    s3 = boto3.client("s3", region_name=args.region)
    ok = (".pdf", ".txt", ".docx", ".html", ".htm")
    files = sorted(f for f in glob.glob(os.path.join(HERE, "kb-docs", "*")) if f.lower().endswith(ok))
    if not files:
        sys.exit("No .pdf, .txt, .docx or .html files in kb-docs/")
    keep = {os.path.basename(f) for f in files}
    for o in s3.list_objects_v2(Bucket=bucket).get("Contents", []):
        if o["Key"] not in keep:
            s3.delete_object(Bucket=bucket, Key=o["Key"])
            print(f"  Removed old file {o['Key']}")
    types = {".html": "text/html", ".htm": "text/html", ".txt": "text/plain", ".pdf": "application/pdf"}
    for f in files:
        ext = os.path.splitext(f)[1].lower()
        extra = {"ContentType": types[ext]} if ext in types else {}
        s3.upload_file(f, bucket, os.path.basename(f), ExtraArgs=extra)
        print(f"  Uploaded {os.path.basename(f)}")


def find_assistant(args):
    q = boto3.client("qconnect", region_name=args.region)
    for page in q.get_paginator("list_assistants").paginate():
        for a in page["assistantSummaries"]:
            if a["name"] == args.assistant_name:
                return q, a["assistantId"]
    sys.exit(f"AI agent domain {args.assistant_name} not found")


def prompt(args):
    q, aid = find_assistant(args)
    target = f"{args.prefix}Prompt"
    pid = None
    tok = None
    while True:
        kw = {"assistantId": aid, "origin": "CUSTOMER"}
        if tok:
            kw["nextToken"] = tok
        r = q.list_ai_prompts(**kw)
        for p in r["aiPromptSummaries"]:
            if p["name"] == target:
                pid = p["aiPromptId"]
        tok = r.get("nextToken")
        if not tok or pid:
            break
    if not pid:
        sys.exit(f"AI prompt {target} not found. Create it in Part 1 first.")
    text = open(os.path.join(HERE, "ai-agent", "orchestration-prompt.yaml")).read()
    q.update_ai_prompt(assistantId=aid, aiPromptId=pid, visibilityStatus="PUBLISHED",
                       templateConfiguration={"textFullAIPromptEditTemplateConfiguration": {"text": text}})
    v = q.create_ai_prompt_version(assistantId=aid, aiPromptId=pid).get("versionNumber")
    print(f"  Prompt {target} updated, new version {v}")


def list_bucket_integrations(ai, uri):
    out, tok = [], None
    while True:
        r = ai.list_data_integrations(**({"NextToken": tok} if tok else {}))
        out += [d for d in r["DataIntegrations"] if d.get("SourceURI", "").rstrip("/") == uri]
        tok = r.get("NextToken")
        if not tok:
            return out


def kb(args, bucket, alias):
    """Create the S3 data integration (if missing), the knowledge base, and link it to the AI agent domain."""
    ai = boto3.client("appintegrations", region_name=args.region)
    kms = boto3.client("kms", region_name=args.region)
    q, aid = find_assistant(args)
    uri = f"s3://{bucket}"
    key_arn = kms.describe_key(KeyId=alias)["KeyMetadata"]["Arn"]
    dis = list_bucket_integrations(ai, uri)
    if dis:
        di_arn = dis[0]["Arn"]
        print(f"  Using data integration {dis[0]['Name']}")
    else:
        di_arn = ai.create_data_integration(Name=f"{args.prefix}KbSource", SourceURI=uri, KmsKey=key_arn)["Arn"]
        print(f"  Data integration created for {uri}")
    name = f"{args.prefix}KB"
    kbs = q.list_knowledge_bases()["knowledgeBaseSummaries"]
    k = next((x for x in kbs if x["name"] == name), None)
    if k:
        kb_id = k["knowledgeBaseId"]
        print(f"  Knowledge base exists: {name}")
    else:
        try:
            kb_id = q.create_knowledge_base(
                name=name, knowledgeBaseType="EXTERNAL",
                sourceConfiguration={"appIntegrations": {"appIntegrationArn": di_arn}},
                serverSideEncryptionConfiguration={"kmsKeyId": key_arn})["knowledgeBase"]["knowledgeBaseId"]
            print(f"  Knowledge base created: {name} ({kb_id})")
        except ClientError as e:
            code = e.response["Error"]["Code"]
            print(f"  CreateKnowledgeBase failed: {code}: {e.response['Error']['Message']}")
            if code == "ServiceQuotaExceededException":
                print("  Your account has the maximum number of S3/external knowledge bases.")
                print("  List them: aws qconnect list-knowledge-bases --query \"knowledgeBaseSummaries[?knowledgeBaseType=='EXTERNAL'].[name,knowledgeBaseId]\" --output table")
                print("  Delete one you no longer use, then run this step again.")
            sys.exit(1)
    linked = [a.get("associationData", {}).get("knowledgeBaseAssociation", {}).get("knowledgeBaseId")
              for a in q.list_assistant_associations(assistantId=aid)["assistantAssociationSummaries"]]
    if kb_id in linked:
        print(f"  Already linked to {args.assistant_name}")
    else:
        q.create_assistant_association(assistantId=aid, associationType="KNOWLEDGE_BASE",
                                       association={"knowledgeBaseId": kb_id})
        print(f"  Linked to {args.assistant_name}")
    return kb_id


def status(args):
    q, aid = find_assistant(args)
    name = f"{args.prefix}KB"
    k = next((x for x in q.list_knowledge_bases()["knowledgeBaseSummaries"] if x["name"] == name), None)
    if not k:
        sys.exit(f"Knowledge base {name} not found. Run the kb step first.")
    c = q.list_contents(knowledgeBaseId=k["knowledgeBaseId"]).get("contentSummaries", [])
    print(f"  {name}: {k['status']}, {len(c)} documents imported")
    for x in c:
        print(f"    {x['title']}: {x['status']}")
    if not c:
        print("  Nothing yet. The first import usually takes 5 to 20 minutes.")


def cleanup(args, bucket, alias):
    if not args.yes and input(f"Delete the knowledge base, bucket {bucket} and key {alias}? (yes/no) ") != "yes":
        return
    if args.assistant_name:
        q, aid = find_assistant(args)
        name = f"{args.prefix}KB"
        for k in q.list_knowledge_bases()["knowledgeBaseSummaries"]:
            if k["name"] == name:
                for a in q.list_assistant_associations(assistantId=aid)["assistantAssociationSummaries"]:
                    if a.get("associationData", {}).get("knowledgeBaseAssociation", {}).get("knowledgeBaseId") == k["knowledgeBaseId"]:
                        q.delete_assistant_association(assistantId=aid, assistantAssociationId=a["assistantAssociationId"])
                q.delete_knowledge_base(knowledgeBaseId=k["knowledgeBaseId"])
                print(f"  Deleted knowledge base {name}")
    else:
        print("  Skipping the knowledge base (add --assistant-name to delete it too)")
    ai = boto3.client("appintegrations", region_name=args.region)
    for d in list_bucket_integrations(ai, f"s3://{bucket}"):
        try:
            ai.delete_data_integration(DataIntegrationIdentifier=d["Arn"])
            print(f"  Deleted data integration {d['Name']}")
        except ClientError as e:
            print(f"  Data integration {d['Name']}: {e.response['Error']['Code']}")
    s3 = boto3.resource("s3", region_name=args.region)
    try:
        b = s3.Bucket(bucket)
        b.objects.all().delete()
        b.delete()
        print(f"  Deleted bucket {bucket}")
    except ClientError as e:
        print(f"  Bucket: {e.response['Error']['Code']}")
    kms = boto3.client("kms", region_name=args.region)
    try:
        kid = kms.describe_key(KeyId=alias)["KeyMetadata"]["KeyId"]
        kms.delete_alias(AliasName=alias)
        kms.schedule_key_deletion(KeyId=kid, PendingWindowInDays=7)
        print(f"  KMS key scheduled for deletion in 7 days")
    except ClientError:
        print("  KMS key not found")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["bucket", "kb", "status", "upload", "prompt", "cleanup"])
    ap.add_argument("--prefix", default="SecureLife-AiAgent-")
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", "us-west-2"))
    ap.add_argument("--assistant-name")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    boto3.setup_default_session(region_name=args.region)
    acct, bucket, alias = names(args)

    if args.step == "bucket":
        ensure_key(args, acct, alias)
        ensure_bucket(args, acct, bucket)
        upload(args, bucket)
        print(f"\nDone. Next: the kb step, or in the AWS console: Amazon Connect > your instance >"
              f" AI agents > Add integration > S3, bucket {bucket}, key {alias}.")
    elif args.step == "upload":
        upload(args, bucket)
        print("\nUploaded. The knowledge base picks up changes after a few minutes.")
    elif args.step == "prompt":
        if not args.assistant_name:
            sys.exit("--assistant-name is required")
        prompt(args)
        print("\nNext: AI agent designer > your AI agent > select this prompt version,"
              " add the Retrieve tool, publish.")
    elif args.step == "kb":
        if not args.assistant_name:
            sys.exit("--assistant-name is required")
        kb(args, bucket, alias)
        print("\nDone. Check the import with the status step in a few minutes.")
    elif args.step == "status":
        if not args.assistant_name:
            sys.exit("--assistant-name is required")
        status(args)
    else:
        cleanup(args, bucket, alias)


if __name__ == "__main__":
    main()
