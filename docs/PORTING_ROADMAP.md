# Porting Roadmap

## Phase 0: Safety Prep

- Confirm `.env`, databases, logs, generated emails, and private exports are ignored.
- Confirm the sanitized source runs from a clean checkout.
- Do not paste real customer data into Git.

## Phase 1: Language Prototype

Rename visible UI text:

- Outreach Workspace -> Service CRM
- Today Queue -> Today Route
- Lead Review -> Customer Review
- Discovery Lab -> Lead Intake
- Draft Studio -> Message Center
- Response Monitor -> Customer Replies

Keep database tables unchanged.

## Phase 2: Add Service CRM Tables

Add:

- `customers`
- `service_addresses`
- `service_jobs`
- `subscriptions`
- `payments`
- `message_templates`
- `customer_events`

Keep old outreach tables during transition.

## Phase 3: Customer Import

Add CSV import for `templates/customers.sample.csv`.

Avoid duplicates by email, phone, and customer/address match.

## Phase 4: Service Jobs

Add job creation, listing, status changes, and timeline events.

## Phase 5: Today Route UI

Show scheduled jobs by date with route order, address, bin count, status, payment status, and access notes.

## Phase 6: Message Center

Adapt draft generation into customer message drafts:

- quote reply
- booking confirmation
- reminder
- completion message
- weather delay
- payment follow-up

No auto-send.

## Phase 7: Payments

Add manual payment tracking, unpaid jobs queue, and payment reminder drafts.

## Phase 8: Cleanup Old Outreach Concepts

After service CRM workflows work, rename or retire old outreach-specific modules.

