# Payment Processing System

A financial transaction processing engine built from first principles: idempotent payment operations that safely handle retries and network failures, a double-entry accounting ledger that guarantees every dollar is accounted for, real-time fraud scoring using rule-based and ML-based signals, webhook delivery with exponential backoff and exactly-once semantics, and end-of-day reconciliation that catches discrepancies between internal records and external payment processors. Demonstrates the core architecture behind Stripe, Square, and Adyen — and why payment systems demand a level of correctness and reliability that most software never needs.

## Theory & Background

### Why Payment Systems Are Hard

Payment processing sits at the intersection of distributed systems, financial accounting, and regulatory compliance. The fundamental challenge is that **money cannot be created or destroyed by software bugs**. If a server crashes halfway through a transaction, the system must recover to a consistent state — the customer is either charged or not, never double-charged, and never given free goods.

This is harder than it sounds because payment processing involves multiple external systems (card networks, banks, fraud services) connected by unreliable networks. A request to charge a credit card might succeed on the bank's side but the response might be lost due to a network timeout. Without careful design, the system would retry the charge, resulting in a double payment.

The three pillars of a correct payment system are: **idempotency** (the same operation applied multiple times has the same effect as applying it once), **double-entry bookkeeping** (every movement of money is recorded as both a debit and a credit, so the books always balance), and **reconciliation** (periodic verification that internal records match external reality).

### Architecture Overview

The system processes payments through a pipeline: the client submits a payment intent with an idempotency key, the fraud engine scores the transaction, the ledger records the double-entry, the executor communicates with the payment processor, and webhooks notify external systems of the outcome.

```mermaid
flowchart TD
    Client["Client / Merchant"]
    API["Payment API"]
    Idemp["Idempotency Layer"]
    Fraud["Fraud Engine"]
    Ledger["Double-Entry Ledger"]
    Exec["Payment Executor"]
    Processor["External Processor (Visa, Mastercard)"]
    Webhook["Webhook Dispatcher"]
    Recon["Reconciliation Engine"]

    Client -->|"POST /payments (idempotency key)"| API
    API --> Idemp
    Idemp -->|"New request"| Fraud
    Idemp -->|"Duplicate"| API
    Fraud -->|"Score < threshold"| Ledger
    Fraud -->|"Score ≥ threshold"| API
    Ledger -->|"Debit + Credit recorded"| Exec
    Exec -->|"Charge request"| Processor
    Processor -->|"Result"| Exec
    Exec --> Ledger
    Exec --> Webhook
    Webhook -->|"POST callback"| Client

    Recon -->|"Compare"| Ledger
    Recon -->|"Compare"| Processor

    style Idemp fill:#3498db,color:#fff
    style Fraud fill:#e74c3c,color:#fff
    style Ledger fill:#2ecc71,color:#fff
    style Exec fill:#f39c12,color:#fff
```

### Idempotent Transactions

Idempotency guarantees that if a client sends the same payment request multiple times (due to retries, network timeouts, or client bugs), the payment is only processed once. The client includes an **idempotency key** — a unique identifier for the operation — with every request.

The idempotency layer works as follows:

```math
\text{process}(k, \text{request}) = \begin{cases} \text{stored\_response}(k) & \text{if } k \in \text{idempotency\_store} \\ \text{execute\_and\_store}(k, \text{request}) & \text{otherwise} \end{cases}
```

The idempotency store maps keys to responses. Before processing a request, the system checks if the key already exists. If it does, the stored response is returned without re-executing the operation. If it doesn't, the operation is executed and the response is stored atomically.

**Critical requirement**: The check-and-store must be atomic. If two identical requests arrive simultaneously, only one should execute. This is implemented using a database-level unique constraint on the idempotency key, combined with a compare-and-swap operation:

```math
\text{CAS}(k, \text{null}, \text{in\_progress}) \to \begin{cases} \text{success} & \text{first writer wins} \\ \text{failure} & \text{key already exists} \end{cases}
```

Idempotency keys have a TTL (typically 24-48 hours) after which they expire, allowing the same key to be reused for a genuinely new transaction.

### Double-Entry Ledger

Double-entry bookkeeping is the foundation of financial accounting, invented in 15th-century Italy and still used by every financial institution today. The principle is simple: **every transaction is recorded as two entries — a debit from one account and a credit to another — and the sum of all debits must equal the sum of all credits**.

```math
\sum_i \text{debit}_i = \sum_i \text{credit}_i \quad \forall \text{ time}
```

This invariant is the system's ultimate consistency check. If it ever fails, money has been created or destroyed — a bug that must be found and fixed immediately.

A payment of amount $A$ from customer $C$ to merchant $M$ through the platform generates the following ledger entries:

```math
\begin{aligned}
&\text{Debit: } \text{Customer}(C).\text{balance} \quad -A \\
&\text{Credit: } \text{Platform}.\text{holding} \quad +A \\
&\text{Debit: } \text{Platform}.\text{holding} \quad -A \\
&\text{Credit: } \text{Merchant}(M).\text{balance} \quad +A \\
&\text{Debit: } \text{Merchant}(M).\text{balance} \quad -\text{fee} \\
&\text{Credit: } \text{Platform}.\text{revenue} \quad +\text{fee}
\end{aligned}
```

The ledger is **append-only** — entries are never modified or deleted. Corrections are made by adding new entries that reverse the original (a "reversal" or "void"). This creates a complete audit trail.

```mermaid
sequenceDiagram
    participant C as Customer
    participant API as Payment API
    participant F as Fraud Engine
    participant L as Ledger
    participant P as Processor (Visa)
    participant M as Merchant

    C->>API: Pay $100 to Merchant (key: abc-123)
    API->>API: Check idempotency key
    API->>F: Score transaction
    F-->>API: Score: 0.12 (low risk)

    API->>L: Create pending entries
    Note over L: Debit Customer $100<br/>Credit Holding $100

    API->>P: Authorize $100
    P-->>API: Authorized (auth_code: XYZ)

    API->>L: Confirm entries, add settlement
    Note over L: Debit Holding $100<br/>Credit Merchant $97<br/>Debit Merchant $3 (fee)<br/>Credit Revenue $3

    API->>P: Capture $100
    P-->>API: Captured

    API-->>C: Payment successful
    API->>M: Webhook: payment.completed
```

### Fraud Scoring

The fraud engine evaluates every transaction before it's processed, assigning a risk score between 0 (safe) and 1 (fraudulent). The score combines multiple signals:

**Rule-based signals** catch known fraud patterns:
- Transaction amount exceeds the customer's historical average by more than $k$ standard deviations
- Multiple transactions from different geographic locations within a short time window
- Card number appears on a known-compromised list
- Transaction velocity exceeds a threshold (e.g., more than 5 transactions in 10 minutes)

**ML-based signals** catch patterns that rules miss:
- Feature vector includes transaction amount, time of day, merchant category, device fingerprint, and historical behavior
- The model outputs a probability of fraud

The final score is a weighted combination:

```math
\text{score} = w_{\text{rules}} \cdot s_{\text{rules}} + w_{\text{ml}} \cdot s_{\text{ml}}
```

The system takes action based on score thresholds:

```math
\text{action}(\text{score}) = \begin{cases} \text{approve} & \text{if score} < \tau_{\text{low}} \\ \text{review} & \text{if } \tau_{\text{low}} \leq \text{score} < \tau_{\text{high}} \\ \text{decline} & \text{if score} \geq \tau_{\text{high}} \end{cases}
```

Setting thresholds involves a tradeoff: lower $\tau_{\text{high}}$ catches more fraud but increases false positives (legitimate transactions declined), which frustrates customers and loses revenue.

### Webhook Delivery

Webhooks notify external systems (merchants, accounting software, analytics) when payment events occur. The challenge is **reliable delivery** — the recipient's server might be down, slow, or returning errors.

The webhook dispatcher implements **at-least-once delivery** with exponential backoff:

```math
t_{\text{retry}}(n) = \min(t_{\text{base}} \cdot 2^n + \text{jitter}, t_{\text{max}})
```

where $n$ is the retry attempt, $t_{\text{base}}$ is the initial delay (e.g., 1 second), and $t_{\text{max}}$ is the maximum delay (e.g., 1 hour). Jitter (random noise) prevents thundering herd problems when many webhooks retry simultaneously.

Each webhook includes a **signature** (HMAC-SHA256 of the payload using a shared secret) so the recipient can verify authenticity:

```math
\text{signature} = \text{HMAC-SHA256}(\text{secret}, \text{timestamp} \| \text{payload})
```

### Reconciliation

Reconciliation is the process of comparing internal records (the ledger) against external records (payment processor settlement reports) to find discrepancies. It runs daily and catches:

- **Missing transactions**: Recorded internally but not in the processor's report (or vice versa)
- **Amount mismatches**: Same transaction ID but different amounts
- **Status mismatches**: Internal record says "captured" but processor says "declined"

```mermaid
stateDiagram-v2
    [*] --> Pending: Payment initiated

    Pending --> Authorized: Processor approves
    Pending --> Declined: Processor declines
    Pending --> Failed: Network error

    Authorized --> Captured: Settlement requested
    Authorized --> Voided: Cancelled before capture

    Captured --> Settled: Funds transferred (T+1 to T+3)
    Captured --> Disputed: Customer chargeback

    Disputed --> Settled: Dispute resolved in merchant's favor
    Disputed --> Refunded: Dispute resolved in customer's favor

    Settled --> Refunded: Merchant initiates refund
    Settled --> [*]: Reconciled

    Failed --> Pending: Retry
    Refunded --> [*]: Reconciled
```

The reconciliation algorithm matches records by transaction ID and compares amounts and statuses:

```math
\text{discrepancy}(t) = \{a \in \text{attrs} : \text{internal}(t, a) \neq \text{external}(t, a)\}
```

Unmatched records are flagged for manual review. The reconciliation report includes the total discrepancy amount, the number of mismatched records, and a breakdown by discrepancy type.

### Tradeoffs and Alternatives

| Aspect | This Implementation | Alternative | Tradeoff |
|--------|-------------------|-------------|----------|
| **Idempotency** | Database-backed key store with CAS | Client-generated UUIDs only, server-side deduplication window | Database-backed is reliable but adds latency; client UUIDs are simple but don't prevent server-side duplicates; deduplication windows are fast but have a time limit |
| **Ledger** | Append-only double-entry with reversals | Single-entry with balance tracking, event-sourced ledger | Double-entry is the gold standard for auditability; single-entry is simpler but harder to audit; event-sourcing provides full history but requires careful snapshot management |
| **Fraud scoring** | Hybrid rules + ML with threshold-based actions | Rules only, ML only, manual review for all transactions | Hybrid catches both known and novel patterns; rules-only misses new fraud types; ML-only is a black box for compliance; manual review doesn't scale |
| **Webhook delivery** | At-least-once with exponential backoff | At-most-once (fire and forget), exactly-once (two-phase commit) | At-least-once is reliable and simple; at-most-once loses events; exactly-once requires complex coordination and is rarely worth the cost for webhooks |
| **Reconciliation** | Daily batch comparison by transaction ID | Real-time streaming reconciliation, periodic sampling | Daily batch is simple and sufficient for most volumes; streaming catches issues faster but is complex; sampling reduces cost but may miss rare discrepancies |

### Key References

- Kleppmann, "Designing Data-Intensive Applications" (2017), Chapter 12: The Future of Data Systems — [O'Reilly](https://www.oreilly.com/library/view/designing-data-intensive-applications/9781491903063/)
- Fowler, "Patterns of Enterprise Application Architecture" (2002), Double-Entry Bookkeeping — [martinfowler.com](https://martinfowler.com/eaaCatalog/)
- Stripe Engineering, "Idempotency Keys: How Stripe Prevents Double Charges" — [stripe.com/blog](https://stripe.com/blog/idempotency)
- Narayan et al., "Reliable Webhooks" — [webhooks.fyi](https://webhooks.fyi/)
- PCI DSS v4.0, Payment Card Industry Data Security Standard — [pcisecuritystandards.org](https://www.pcisecuritystandards.org/)

## Real-World Applications

Payment processing is the financial backbone of the internet economy. Every online purchase, subscription renewal, marketplace payout, and in-app transaction flows through a payment system that must handle money correctly under all conditions — network failures, concurrent requests, fraud attempts, and regulatory requirements. Getting it wrong means lost revenue, regulatory fines, or customer trust destroyed.

| Industry | Use Case | Impact |
|----------|----------|--------|
| **E-commerce** | Processing credit card payments, handling refunds and chargebacks, managing multi-currency transactions for global storefronts | Enables billions of dollars in daily online commerce; idempotent transactions prevent double-charges that would otherwise cost merchants 1-3% of revenue in disputes |
| **Fintech** | Peer-to-peer transfers, digital wallets, and neobank transaction processing with real-time fraud detection and regulatory compliance | Real-time fraud scoring blocks 95%+ of fraudulent transactions while keeping false positive rates under 1%, preserving both security and user experience |
| **Marketplace platforms** | Split payments between buyers, sellers, and the platform, with automated fee calculation, escrow holding, and multi-party settlement | Double-entry ledger ensures every dollar is accounted for across complex multi-party flows; reconciliation catches discrepancies before they become financial losses |
| **Subscription billing** | Recurring payment processing with dunning (retry logic for failed payments), proration for plan changes, and usage-based billing | Webhook-driven architecture enables real-time billing events; exponential backoff retry logic recovers 15-30% of initially-failed subscription payments |
| **B2B payments** | Invoice processing, net-30/60/90 payment terms, batch ACH transfers, and cross-border wire transfers with compliance checks | Automated reconciliation reduces manual accounting work by 80%+; audit trails satisfy SOX compliance requirements for public companies |

## Project Structure

```
payment-processing-system/
├── src/
│   ├── __init__.py
│   ├── transactions/
│   │   ├── __init__.py
│   │   ├── payment.py             # Payment intent creation, authorization, capture, refund
│   │   ├── idempotency.py         # Idempotency key store with CAS and TTL expiration
│   │   └── processor.py           # External payment processor interface (simulated Visa/MC)
│   ├── ledger/
│   │   ├── __init__.py
│   │   ├── entries.py             # Double-entry bookkeeping: debit/credit pairs, reversals
│   │   ├── accounts.py            # Account management: customer, merchant, platform, holding
│   │   └── reconciliation.py      # Daily reconciliation: match internal vs external records
│   ├── fraud/
│   │   ├── __init__.py
│   │   ├── scoring.py             # Fraud score computation: rule-based + ML signal fusion
│   │   ├── rules.py               # Rule engine: velocity checks, amount anomalies, blocklists
│   │   └── features.py            # Feature extraction: transaction history, device, geolocation
│   └── webhooks/
│       ├── __init__.py
│       ├── dispatcher.py          # Webhook delivery: queue, retry with exponential backoff
│       ├── signing.py             # HMAC-SHA256 payload signing and verification
│       └── subscriptions.py       # Webhook endpoint registration and event filtering
├── requirements.txt
├── .gitignore
└── README.md
```

## Quick Start

```bash
pip install -r requirements.txt

# Process a payment with idempotency
python -m src.transactions.payment --amount 99.99 --currency USD --customer cust_001 --merchant merch_001 --key pay_abc123

# View the double-entry ledger
python -m src.ledger.entries --show-all --verify-balance

# Score a transaction for fraud
python -m src.fraud.scoring --amount 5000 --customer cust_001 --velocity 8 --country US

# Dispatch webhooks for a payment event
python -m src.webhooks.dispatcher --event payment.completed --payload '{"id": "pay_001", "amount": 99.99}'

# Run daily reconciliation against processor settlement report
python -m src.ledger.reconciliation --date 2024-01-15 --processor-report settlement.csv
```

## Implementation Details

### What makes this non-trivial

- **Atomic idempotency with concurrent request handling**: The idempotency layer must handle the case where two identical requests arrive at the same millisecond. The implementation uses a database-level unique constraint on the idempotency key combined with optimistic locking — the first request to insert the key wins, and the second receives the first's response. This requires careful handling of the race condition between "key not found" and "insert key."
- **Double-entry invariant enforcement**: Every operation that touches the ledger must create balanced debit/credit pairs. The implementation wraps all ledger mutations in a transaction that verifies $\sum \text{debits} = \sum \text{credits}$ before committing. If the invariant is violated, the transaction is rolled back and an alert is raised — this is a "stop the world" error in a payment system.
- **Fraud scoring with explainability**: The fraud engine doesn't just output a score — it explains which signals contributed to the score and by how much. This is required for compliance (regulators need to know why a transaction was declined) and for fraud analysts who review flagged transactions. The implementation tracks each signal's contribution to the final score.
- **Webhook delivery with exactly-once semantics for the sender**: The dispatcher guarantees that each webhook is delivered at least once, but the implementation also deduplicates on the sender side — if a webhook delivery is retried due to a timeout, the system checks whether the previous attempt actually succeeded (by querying the delivery log) before resending. This prevents duplicate notifications even when the recipient's acknowledgment is lost.
- **Reconciliation with fuzzy matching**: Real-world settlement reports don't always match internal records exactly — amounts may differ by fractions of a cent due to rounding, timestamps may be in different timezones, and transaction IDs may use different formats. The reconciliation engine uses configurable tolerance thresholds and ID normalization to handle these discrepancies.
