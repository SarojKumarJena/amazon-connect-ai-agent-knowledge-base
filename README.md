# Amazon Connect AI agent: knowledge base answers after OTP verification (Part 2)

Part 2 of the SecureLife demo series. The native Amazon Connect AI agent (formerly Amazon Q in Connect) verifies the caller with an email OTP, exactly as in Part 1, and then answers general policy questions from a knowledge base of company documents stored in Amazon S3.

| Part | What it adds | Repo |
|---|---|---|
| 1 | Conversational IVR, email OTP verification with flow modules as tools, menu routing, agent screen pop | [amazon-connect-ai-agent-email-otp](https://github.com/SarojKumarJena/amazon-connect-ai-agent-email-otp) |
| **2** | **Knowledge base answers with the Retrieve tool** | this repo |
| 3 | Self-service on the caller's own policy (coming next) | — |

Full walkthrough: [Amazon Connect AI agent knowledge base (kloudmint.com)](https://kloudmint.com/blog/amazon-connect-ai-agent-knowledge-base/)

> SecureLife is a fictional company. The documents in `kb-docs/` are demo content, not real insurance terms.

## What the caller experiences

> **AI agent:** You are verified. You can ask me about our policies, claims, payments or renewals, or I can connect you to our team.
> **Caller:** How long do I get to pay if I miss a premium?
> **AI agent:** You have a grace period of thirty days, or fifteen days if you pay monthly, and your cover continues during that time. Is there anything else I can help with?
> **Caller:** What is my premium amount?
> **AI agent:** Our payments team can help with your account details. Shall I connect you now?

The AI agent:

- answers only after a VALID OTP verification,
- answers only from the documents, and says so when the answer is not there,
- transfers questions about the caller's own account (premium, claim status, address) with the reason `account_question`,
- politely declines questions that are not about SecureLife,
- adds the questions it already answered to the summary the agent sees.

## Architecture

![Architecture](docs/architecture.png)

```mermaid
flowchart LR
    Caller((Caller)) --> Flow[Inbound flow]
    Flow --> Bot[Conversational AI bot]
    Bot --> Agent[Connect AI agent<br/>orchestrator + prompt]
    Agent -->|SendOtp / VerifyOtp| Modules[Flow modules as tools]
    Modules --> OTP[OTP Lambdas<br/>from Part 1]
    Agent -->|Retrieve| KB[(Knowledge base)]
    S3[(S3 bucket<br/>kb-docs)] -->|AppIntegrations sync| KB
    Agent -->|Escalate / Complete| Flow
    Flow --> Queues[Queues + agent screen pop]
```

## What is in this repo

```
kb-docs/                         5 SecureLife documents (HTML): products, claims, payments, renewals, FAQ
ai-agent/orchestration-prompt.yaml   Part 2 prompt: OTP first, then answers from Retrieve
kb_setup.py                      CloudShell script: bucket, knowledge base, prompt, upload, cleanup
.github/workflows/ci.yml         basic checks
```

## Prerequisites

- Part 1 deployed and working: [amazon-connect-ai-agent-email-otp](https://github.com/SarojKumarJena/amazon-connect-ai-agent-email-otp) (AI agent domain, AI agent, prompt, OTP flow modules, bot and flows).
- AWS CloudShell in the same Region as your Amazon Connect instance, with an admin role.
- A free slot for an external (S3) knowledge base. An account has a small quota for these; see Troubleshooting.

## Deploy

Use the same `--prefix` and AI agent domain name as in Part 1.

```bash
git clone https://github.com/SarojKumarJena/amazon-connect-ai-agent-knowledge-base
cd amazon-connect-ai-agent-knowledge-base

# 1. Private S3 bucket + KMS key, upload the documents
python3 kb_setup.py bucket --prefix SecureLife-AiAgent- --region us-west-2

# 2. Knowledge base from the bucket, linked to your AI agent domain
python3 kb_setup.py kb --prefix SecureLife-AiAgent- --region us-west-2 --assistant-name <AI agent domain>

# 3. Wait for the import (usually 5 to 20 minutes the first time)
python3 kb_setup.py status --prefix SecureLife-AiAgent- --region us-west-2 --assistant-name <AI agent domain>

# 4. Put the Part 2 prompt into your existing AI prompt and publish a new version
python3 kb_setup.py prompt --prefix SecureLife-AiAgent- --region us-west-2 --assistant-name <AI agent domain>
```

Step 2 can also be done in the AWS console: Amazon Connect, your instance, **AI agents**, **Add integration**, **S3**, then choose the bucket and the key the script printed.

### Two steps in the Amazon Connect admin website

1. **Security profile** used by the AI agent (Part 1: `<prefix>ToolAccess`): under **Workspace Applications**, tick **Connect assistant: View**. Without it the Retrieve tool shows *Insufficient*.
2. **AI agent designer**, your orchestration AI agent:
   - select the new prompt version,
   - **Add tool**, **Retrieve**, with an instruction such as: *Search SecureLife policy documents for general questions about plans, coverage, claims process, documents needed, premiums, payments, grace period, renewals and policy changes. Use only after the caller is verified. Pass a short search phrase.*
   - check that SendOtp, VerifyOtp, Escalate and Complete are still there, save and publish, and keep it as the default Self Service agent.

## Test calls

Verify with the OTP, then ask:

| Question | Expected |
|---|---|
| How long is the grace period? | 30 days, or 15 days for monthly payments |
| What documents do I need for a death claim? | The first few documents, with an offer for more |
| Can I change my nominee over the phone? | No, it needs a signed form |
| What is my premium amount? | Offers to transfer to the payments team |
| What is the weather today? | Says it can only help with SecureLife questions |

## Change a document and watch the answer change

```bash
# edit kb-docs/03-premiums-and-payments.html, then
python3 kb_setup.py upload --prefix SecureLife-AiAgent- --region us-west-2
```

The upload step also removes files from the bucket that are no longer in `kb-docs/`. Changes reach the knowledge base after a few minutes.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Console shows **UnknownError** when adding the S3 integration | Quota for external knowledge bases reached. The console still creates a data integration each time. | Run the `kb` step to see the real error, delete an unused external knowledge base (`aws qconnect delete-knowledge-base --knowledge-base-id <id>`), then run `kb` again |
| Console warning **Unsupported File Types** | Only .pdf, .txt, .docx and .html/.htm are imported | Keep documents in one of these formats (this repo uses HTML) |
| `status` shows 0 documents | The first import has not run yet | Wait up to 20 minutes, or run the `upload` step again |
| Retrieve tool shows **Insufficient** | The AI agent's security profile cannot read the knowledge base | Tick **Workspace Applications, Connect assistant: View**, save, then save the AI agent again |
| AI says it has no information | The question is not covered, or the search phrase missed | Add the content to a document, or reword the FAQ |

## Clean up

```bash
python3 kb_setup.py cleanup --prefix SecureLife-AiAgent- --region us-west-2 --assistant-name <AI agent domain> --yes
```

This removes the knowledge base link, the knowledge base, the S3 data integrations, the bucket, and schedules the KMS key for deletion. Then remove the Retrieve tool from the AI agent, or switch back to the Part 1 prompt version. Part 1 resources are not touched.

## Cost

Pay per use: Amazon Connect AI agent usage, a few S3 objects and one KMS key (about 1 USD per month while it exists). Run the cleanup when you are done.

## License

MIT
