# Business Requirements Document (BRD): Ledgerly (with 3.6)

## Document Control

| Field | Value |
|-------|-------|
| Version | 1.0 |

## 1. Executive Summary

### 1.1 Purpose
Ledgerly is a small expense-tracking API for teams.

## 2. Business Context

### 2.2 Business Objectives

| ID | Objective | Success Metric | Target |
|----|-----------|----------------|--------|
| BO-001 | Let a team record and categorise expenses through a REST API | p95 latency of POST /expenses | under 200 ms |
| BO-002 | Give finance a monthly export they can trust | export reconciles with the ledger | 100% |
| BO-003 | [Objective description] | [How measured] | [Target value] |

### 2.4 Stakeholders

| Role | Name | Department | Interest/Influence | Responsibilities |
|------|------|------------|-------------------|------------------|
| Business Owner | Finance lead | Finance | High/High | Requirements sign-off |
| End Users | Team members | All | High/Low | Record expenses |

## 3. Scope

### 3.2 Out of Scope

| Item | Reason | Future Consideration |
|------|--------|---------------------|
| Mobile app | API first | Phase 2 |

### 3.4 Constraints

| Type | Constraint | Impact |
|------|------------|--------|
| Regulatory | Card numbers are never stored | PCI scope stays out |
| Technical | Python 3.12 and PostgreSQL only | Fixed stack |

### 3.6 Intent Engineering (MANDATORY)

#### 3.6.1 Objectives (Ranked by Priority)

| ID | Goal | Signals | Priority | Constraints |
|----|------|---------|----------|-------------|
| obj-1 | Correct ledgers over new features | reconciliation passes | 1 | none |

#### 3.6.2 Trade-Off Rules

| Dimension A | Dimension B | Resolution | Fallback |
|-------------|-------------|------------|----------|
| Speed | Security | Security wins | Security wins |

#### 3.6.3 Delegation Boundaries

| Category | Tasks | Rationale |
|----------|-------|-----------|
| Autonomous | code generation, tests | safe |

#### 3.6.4 Hard Limits (Inviolable)

- No card numbers at rest

## 4. Requirements

### 4.3 Non-Functional Requirements

#### 4.3.2 Security Requirements

| ID | Requirement | Standard/Framework | Implementation |
|----|-------------|-------------------|----------------|
| NFR-S001 | Every endpoint requires an API key | OWASP ASVS V2 | header check |

## 5. Product Specifications

### 5.1 User Personas

#### Persona 1: Field engineer
Records expenses from the road.

#### Persona 2: Finance analyst
Runs the monthly export.

### 5.2 User Journeys

#### Journey 1: Record an expense
Engineer posts an expense.

```
## 3.6 Intent Engineering
This heading is inside a code block and must not count.
```
