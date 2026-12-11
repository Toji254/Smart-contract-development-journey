# MarkTrail interface research and design standard

**Purpose:** Build a distinctive, coherent, accessible university case-tracking product using the existing MarkTrail interface rather than generating a new generic dashboard from scratch.

**Product direction:** MarkTrail coordinates student academic issues and their resolution. The university's existing academic system remains the authoritative source for marks and student records.

## 1. The design problem

A website does not become professional because it uses gradients, rounded cards, icons or animation. Those are surface treatments. A credible product interface is recognizable because its information architecture, language, visual system and interaction details reflect the real work people need to complete.

The goal is not to disguise the use of AI or optimize for AI-detection tools. Visual appearance is not a reliable way to establish authorship. The goal is to remove interchangeable, generic design decisions and make the interface feel considered, specific and dependable.

## 2. Research principles

### Start from the product and its users, not a template
Before designing a page, identify the user role, the task they are trying to complete, the information they need to decide, the next action the system should make clear and the risks of misunderstanding or exposing information.

For MarkTrail, the primary student task is to submit an academic issue and understand its progress. The primary staff task is to take responsibility for a case, perform the next action and make a documented handoff. Management needs to see backlogs and bottlenecks without turning the dashboard into a staff leaderboard.

### Preserve a coherent design system
MarkTrail already has a recognizable visual identity in `web/style.css`: warm off-white page surfaces, deep forest green primary actions, muted sage/olive surfaces, restrained gold accents, dark mode, editorial typography and deliberate focus treatments.

These tokens are the source of truth. New pages should extend existing tokens and shared components rather than introduce a second palette or component vocabulary.

A design system includes foundations, tokens, component patterns, usage guidance and interaction rules—not merely a list of colours. See [Nielsen Norman Group — Design Systems 101](https://www.nngroup.com/articles/design-systems-101/).

### Avoid generic interface patterns
Do not default to gradient heroes with repeated cards, identical KPI tiles on every role workspace, decorative icon circles without a task, unrelated purple/blue gradients, vague product claims, identical layouts for students and staff, fabricated metrics or charts without a decision they support.

Derive each screen from its job, use realistic content and let the information determine the composition. Practitioner writing on AI-looking web design points to repeated layouts, generic copy and interchangeable visual treatments as common causes of a template-like feel. See [21st — How to Make a Site Not Look AI Generated](https://21st.dev/community/blog/how-to-make-a-site-not-look-ai-generated).

### Use concrete product language
Prefer "Your case is with Academic Registry", "We need more information from you", "The Examination Office has received the handoff" and "A reviewer has recorded a decision".

Avoid "Unlock seamless academic experiences", "Empowering your academic journey", "AI-powered transformation" and vague status labels when the responsible office or next step is known.

See [GOV.UK — Writing for GOV.UK](https://www.gov.uk/guidance/content-design/writing-for-gov-uk).

### Design real states, not just the ideal screenshot
Every important screen needs loading, empty, filtered-empty, permission-denied, validation-error, save-in-progress, saved, network-failure and stale-integration states.

Never fabricate a successful submission, notification delivery, university integration or official result update. A generated notification is not proof of delivery; a staff note is not proof that the official system changed.

See [GOV.UK Design System — Error message](https://design-system.service.gov.uk/components/error-message/).

### Use page composition deliberately
Use a clear grid, consistent alignment and a limited set of spacing steps. Typography should establish a hierarchy between page title, section heading, metadata, body and helper text. Use colour for status and emphasis, not decoration.

A staff case workspace should prioritize case identity, student/unit context, status, current owner, activity history and update actions. A student case page should prioritize the latest public update, current responsible office, what the student must do and the history.

See [Nielsen Norman Group — Good Visual Design](https://www.nngroup.com/articles/principles-visual-design/).

### Use motion only to explain a change
Use short transitions for navigation, drawers, loading feedback and status updates. Do not animate every card or use continuous motion for decoration. Respect `prefers-reduced-motion`.

### Make the interface accessible
Target WCAG 2.2 AA: keyboard operation, visible focus, semantic markup, labelled inputs, useful validation, text and icon/label for status (never colour alone), sufficient contrast, comfortable target sizes and responsive layouts.

See [W3C — Web Content Accessibility Guidelines 2.2](https://www.w3.org/TR/WCAG22/).

### Optimize for actual performance
Keep the current lightweight static asset model unless evidence justifies a framework migration. Avoid heavy dependencies for simple lists and forms. Minimize polling, images and font weights. Track Core Web Vitals on mobile and desktop. Google's good thresholds are LCP ≤2.5s, INP ≤200ms and CLS ≤0.1 at the 75th percentile. See [web.dev — Web Vitals](https://web.dev/articles/vitals).

## 3. MarkTrail-specific UX rules

### Student workspace
- Make My cases a primary navigation destination.
- Keep the report form short and guided; do not require the student to select the responsible office.
- Show the case reference, issue category, current status, responsible office/team, latest update and next action.
- Separate student-visible updates from internal staff notes.
- Allow a student to respond only when information has been requested.
- Prevent repeated open submissions for the same assessment/category; direct the student to the existing case.
- Explain that a case submission does not change an official mark.

### Staff workspace
- Show only cases assigned to the staff member or their team, except authorized institution-wide roles.
- Support team queues where a case is not yet assigned to an individual.
- Make a referral a real ownership transfer, not just a status label.
- Keep internal work notes separate from student-visible updates.
- Require a reason for proposed or final decisions.
- Do not let a case handler claim that an official mark has changed unless the outcome is confirmed through the institution's approved process.

### Management workspace
- Report open backlog, case age, cases awaiting student action, cases awaiting another office, referral volume, resolution time and reopened cases.
- Show the definitions and time windows behind each measure.
- Avoid simplistic rankings of individual staff. Use department workload and case complexity context.
- Do not show invented/demo numbers as live university performance.

### Integrations
- The university system remains the source of truth for official academic records.
- Display the source and last-synchronized time when data comes from an integration.
- Distinguish "case updated" from "official academic record updated".
- Do not treat an integration outage or stale data as proof that a mark is missing.

## 4. Frontend acceptance checklist

- Existing MarkTrail tokens and typography are used.
- Layout is specific to the job performed on the page.
- All displayed metrics are data-sourced or clearly marked as demonstration values.
- Empty, loading, error, success and permission states exist.
- User-generated text is escaped before rendering.
- Keyboard focus is visible and controls have accessible names.
- Mobile layout is tested at 360px, 390px and 768px.
- Reduced-motion preference is respected.
- No console errors or failed network requests remain in the tested flow.
- No user-facing copy refers to AI generation or pretends an unimplemented integration is live.

## 5. Implementation constraints

- Extend `MarkTrail/web/index.html`, `web/style.css` and `web/app.js` first.
- Keep the Python backend and existing authentication model as the core service.
- Keep `Kimani-12/tracker` read-only. Use its timeline, journey and monitoring concepts where they improve MarkTrail.
- Do not make blockchain a dependency for case intake, assignment, updates or closure.
- Treat university process assumptions, service targets, role permissions and integration access as provisional until validated by authorized school staff.
