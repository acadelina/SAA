# Simulator rules: catches, adaptation, signal strength and seeds

Status: design specification for the Shifting Hulls simulator. Every number
marked *default* or *assumption* is a project choice, not a measurement from
data. Measured values come from the Danish AIS, Global Fishing Watch and
OpenSanctions work described in Section 2 of the Milestone 2 plan.

This file removes ambiguity in four places: what counts as a catch, how hulls
adapt, how strong the agent's advantage channels are, and how random seeds are
used. It is the reference for the simulator code and for the evaluation
scripts. If the code and this file disagree, the code is wrong.

**Notation.** N = hulls in the fleet (default 1000). S = shadow hulls at day 0
(default 5% of N = 50). K = inspection budget per day (default 20). D =
simulated days (default 30). s = signal strength, from 0 to 1.

---

## 1. Inspections, catches and replacement

### 1.1 One inspection, one outcome

Each day the system submits exactly K hulls. For each hull the simulator
returns one outcome: `shadow` or `clean`. That is the only ground truth the
running system ever sees. The hidden fleet table stays inside the simulator and
is read only by the evaluation scripts.

### 1.2 A caught shadow hull leaves the active fleet

A hull with outcome `shadow` is **caught**. At the end of that simulated day it
leaves the active fleet. It is not inspected again and it is not counted again.
We model the catch as a detention that takes the vessel out of service. Its
full history remains in the database so that the evaluation can attribute the
catch, but the hull no longer sends AIS and cannot be inspected.

A replacement shadow hull enters the active fleet **before the decision** on
day d + 1 (the next simulated day, `replacement_delay_days = 1`). The
replacement keeps the active shadow count at S = 50, so every daily decision
sees the full pool. It is a new hull (new IMO) with a **warm start**: its
identity history is drawn from the same distribution as the day-0 shadow hulls
(number of prior MMSIs, age and initial AIS-off rate). Without the warm start a
replacement is nearly invisible for several days, and catches would measure
simulation age rather than agent skill.

Replacement is triggered by a catch, not by the agent's score. The agent cannot
create replacements. It can only catch the hulls that are present. A clean hull
is never removed and is never replaced. Fleet size N stays constant. The single
supported value is `caught_shadow_action: remove_and_replace`. A sensitivity
run may raise `replacement_delay_days`; the rules below then still hold.

*Clarification (Dec 2026, issue #12).* The text above left four points open;
the code follows these readings.

- "Same distribution" covers every draw a day-0 shadow hull gets, not only the
  history: identity, ship type, the chance of a second concurrent MMSI, age,
  prior MMSIs and AIS behaviour.
- The warm start is anchored at entry. The replacement's newest prior identity
  hands over to its current MMSI at the start of day d + 1, as a day-0 hull's
  does at day 0, and that history is published before the decision on d + 1.
- The n-th replacement of a run is drawn from the run seed and n alone, so it
  is the same hull whichever method made the catch (Section 6.1, same
  exogenous draws within a seed).
- A caught hull still sends AIS on the day it is caught; it leaves at the end
  of that day. With `replacement_delay_days` above 1 the active fleet is N
  minus the replacements still pending, and returns to N when they enter.

*Changed 13 Dec 2026 (issue #12): Proposed, see `docs/decisions.md` D15.
Needs explicit team approval; it changes "a clean hull is never removed and
is never replaced" above.* **Matched clean turnover.** With replacement
alone, every hull that enters mid-run is shadow. A label-blind picker that
inspects "hulls not seen before" first scored P = 8.1 to 9.9 on the
development seeds, against about 1.1 for random, and a scorer could learn
"new in the data means shadow" with no hidden data reaching training. So,
with `clean_turnover: matched` (the default):

- On a day with c catches, (N - S) / S clean hulls per catch also leave the
  fleet (19 at the defaults). The fractional part is carried to the next
  catch, so the long-run ratio is exact. They are drawn uniformly from the
  clean hulls in service, from a random stream keyed on the run seed and the
  day, so two methods with the same catches so far retire the same hulls.
  Methods with different catch counts retire different hulls; that part of
  the draw cannot be paired.
- A retired clean hull leaves at once, like a caught one: its history stays,
  it sends no AIS from that day on, and it is never replaced under its own
  IMO. The system is not told; it sees only the silence (Section 1.3).
- One new clean hull per retired hull enters with the shadow replacements,
  before the decision on day d + 1, drawn like a day-0 clean hull and
  warm-started and anchored at entry like a replacement. The n-th clean
  newcomer of a run depends on the seed and n alone.
- Every hull, day-0 or newcomer, also sends a few messages under its current
  MMSI during the day before it enters, so whether a hull is visible before
  its first decision does not depend on its label.
- Newcomers enter in a seeded random order, and every batch the simulator
  publishes (warm start, newcomer history, a day's AIS) is sorted by
  timestamp and MMSI, so the order of messages on the stream says nothing
  about which newcomers are shadow.

Newcomers are then shadow at the base rate S / N, N and S stay constant, and
the only label signal a newcomer carries is the one a day-0 hull carries: its
warm-start history. `clean_turnover: none` restores the rule above and is for
sensitivity runs only. Turnover replaces some cooldown-blocked clean hulls by
eligible ones, so the random baseline drops slightly: 1.09 per day at a
7-day cooldown, from 1.12 (Section 1.3).

**Why this rule.** A fixed pool of 50 shadow hulls cannot support 600
inspection slots over 30 days. Unique catches would stop after about 50
catches, and the metric would collapse in the last two thirds of every run.
Steady replacement keeps the shadow pool at S for the whole run and makes
every catch a distinct hull, so there is no question about double counting.
The eligible mix still shifts, because the clean cooldown removes hulls from
the pool (Section 1.3), so the task is not fully stationary. We measure and
report that shift rather than assume it away. The larger cost is that the
simulator is a steady-state testbed, not a model of how the real shadow fleet
grows or shrinks. We state that cost, we do not hide it.

**Rejected alternative.** Keep caught hulls in the fleet and flag them. Then
the scorer and the agent could spend slots on known hulls, "catches per 20
inspections" would mix new catches and repeat catches, and the result would
depend on the counting rule more than on the decisions. The main experiment
does not use the flagging variant.

### 1.3 Cooldown for clean hulls

An inspected clean hull cannot be inspected again for 7 days. This is a
compressed version of the real port-state-control re-inspection cycle, which
is much longer than a run, and it stops an agent from filling slots with the
same clean hulls.

The cooldown has a side effect that must be stated. Inspected clean hulls leave
the eligible pool for a week, so the shadow share among eligible hulls rises
from 5% on day 1 to about 5.6% on day 30, and a uniformly random picker averages
about 1.1 catches per day over the run, against 0.95 on day 1. A 30-day
cooldown would make this much larger (share about 10.8% on day 30, random
baseline about 1.4 per day) and is not used.
The random baseline is therefore measured on the simulator and reported with
the results. The daily counts of eligible hulls and eligible shadow hulls are
logged, and `scripts/analysis/check_simulator_design.py` reproduces all of
these figures.

A plan that names a hull on cooldown, a hull that has left the fleet, or the
same hull twice is invalid. The plan validator rejects it, and the system falls
back to the scorer's top-K for that day (Section 3.1 of the Milestone 2 plan).
The invalid plan and the fallback are logged.

*Clarification (Dec 2026, issue #12).* "Cannot be inspected again for 7
days" means a clean hull inspected on day d is eligible again from day d + 7,
so two inspections of one clean hull are at least 7 days apart. This is the
convention `scripts/analysis/check_simulator_design.py` uses for the figures
above. A plan is also invalid if it does not name exactly K hulls, or if it
names an identifier the system cannot link to a hull. The validator works
from what the running system knows (Section 1.1), not from the hidden table:
a hull with a `shadow` outcome has left the fleet, and a hull with a `clean`
outcome is on cooldown. A clean hull retired by the matched turnover (Section
1.2) is never inspected, so the system can tell it left only from AIS: a hull
that sent no AIS during the 3 days before the decision is treated as having
left the fleet (Proposed, D12). Three days, not one, because live hulls can
be silent for a whole day. Within those days a plan may still name a retired
hull. The validator cannot know, so the plan is valid; the simulator then
inspects the hull like any clean hull it no longer has at sea: the outcome is
`clean`, the slot is used, the hull goes on cooldown, and the day's
`inspected_retired` count records it. A test checks, every day of a run, that
the system's view agrees with the hidden state on every hull it knows except
for two lags it cannot avoid: a retired hull looks live for up to 2 days after
it left, and a newcomer whose few pre-entry messages all lacked an IMO is not
yet linked to its current MMSI on its entry day.

*Changed 13 Dec 2026 (issue #12): Proposed, see D15.* With matched clean
turnover the random baseline over 30 days is 1.09 catches per day at a 7-day
cooldown (1.30 at 30 days) in `check_simulator_design.py`; the 1.12 and 1.43
above are the figures without turnover.

### 1.4 When the shadow pool is temporarily small

With the default replacement delay of 1 day, replacements arrive before the next
decision, so no plan ever faces a depleted pool. If a sensitivity run uses a
longer `replacement_delay_days`, the active shadow count can dip. For example,
with a delay of 2 days and catches of 20 shadow hulls on two consecutive days,
the decision on the second day sees about 30 active shadow hulls, not 50.

The metric does not change its denominator when the pool is small. Every day
contributes exactly K = 20 inspection slots, even if fewer shadow hulls are
available. This is conservative and treats every method the same. The
evaluation logs `active_shadow_count` for each day as a diagnostic.

A day on which all remaining shadow hulls are caught yields c_d equal to the
pool size, not 20. That day is included without rescaling.

### 1.5 Identities do not create extra catches

The agent inspects hulls, not identifiers. If one hull appears under two MMSIs
on the same day, it is still one hull and one outcome. Picking both identities
in one plan is a duplicate and makes the plan invalid. The identity resolver
exists to join those records before a plan is submitted.

*Clarification (Dec 2026, issue #12).* A plan item may name a hull by IMO or
by MMSI. The validator links an MMSI to a hull only through AIS records the
system has stored that carry both the MMSI and the IMO. Two items that link
to the same hull, two MMSIs or an MMSI and the IMO, are a duplicate. An MMSI
the system has seen with more than one IMO cannot be linked and makes the
plan invalid rather than being guessed at.

---

## 2. Primary and secondary metrics

### 2.1 Primary metric

For one run (one seed, one method, one signal strength):

```
P = (20 / K) * (1 / D) * sum over days d of c_d
```

where c_d is the number of shadow hulls caught on day d. Because a caught hull
leaves the fleet, every catch is a unique hull, so c_d is both the unique count
and the raw catch count. With K = 20 the factor is 1 and P is the mean number
of catches per day. With a different K the factor expresses the result per 20
inspection slots.

We average over days rather than over inspections because the budget is fixed
at K per day. A day with fewer available shadow hulls is still a full day of
duty. Report P for every method, seed and signal strength. Never pool across
signal strengths.

### 2.2 Secondary metrics

| Metric | Definition | Why it matters |
|---|---|---|
| Precision | (sum c_d) / (K * D) | Share of inspections that catch a shadow hull |
| Wasted clean inspections | K * D - sum c_d | Direct cost to legitimate operators |
| Outside top-K share | Share of the agent's picks that are not in the scorer's top-K that day | Shows whether the agent adds information rather than re-ranking |
| New-hull yield | Share of catches on hulls that entered after day 0 | Falls if the agent only catches the original fleet |
| Post-replacement catch time | Median days from a replacement entering to being caught | Measures how quickly the agent adapts to new hulls |

**One implementation per metric.** These are the definitions the code must use.

- **Post-replacement catch time:** a replacement not caught by day 30 is
  censored, not dropped. Report the number caught within 10 days and a
  Kaplan-Meier median, never the median of caught hulls only.
- **Outside top-K share:** K is 20, the scorer version is the one frozen for
  that run, and the top-K is computed over eligible hulls only.
- **New-hull yield:** catches on hulls that entered after day 0, divided by all
  catches. When there are no catches, report "not defined", not zero.
- **Precision:** catches divided by K times D. It is a per-slot rate. The
  headline is per 20 slots and equals it when K = 20.
- **Adapted-fraction cap:** the cap counts uncaught shadow hulls in the adapted
  state and currently in the fleet. When an adapted hull is caught, its slot
  frees and another hull may adapt later.
- **Text hint:** fixed per hull at creation for the whole run. A replacement
  draws its own hint from the same distribution.
- **Matching compliance event:** same IMO or same MMSI as the identity change,
  published within 1 day of it, counted once per change.

**What the catch count estimates.** The estimand is catches of distinct hulls
per inspection slot under removal and warm replacement. It is not the number of
distinct operators, because a replacement can reproduce the behaviour of the
hull that was caught. That is intended: the question is how many of the 20
daily slots find a shadow hull, not how many criminal networks are dismantled.

---

## 3. Hull adaptation (drift)

Adaptation is the mechanism that creates drift. It is an **assumption** about
how an adversary reacts to enforcement, not a measurement.

### 3.1 Rule

- **Trigger:** at least one shadow catch on day d.
- **Who adapts:** every uncaught shadow hull in the active fleet is a
  candidate. Clean hulls never adapt.
- **Probability:** each candidate adapts with `p_adapt = 0.20`, independently.
  The draw is seeded from the run seed and the day.
- **Delay:** an adapted hull shows its new behaviour from day d + 2. The delay
  models the time needed to repaint, re-register or change procedure.
- **What changes:** the hull hides its history, not only its future. Its
  visible prior identity history is shortened: the registry shows a fraction
  (default 0.30) of its earlier MMSIs, names and flags, so the count of prior
  identities that the churn rule ranks on falls. Its daily probability of an
  AIS-off gap is multiplied by 2.0. The hull keeps operating under its current
  identity; it does not change identity in response.
- **Persistence:** the new behaviour lasts for the rest of the run and does not
  decay. There is no reset and no second adaptation state.
- **Spread:** it applies to the whole uncaught shadow fleet, not only to the
  hulls near the catch. We assume operators learn from observed enforcement.
  This also means drift does not depend on which specific hull the agent
  happened to pick.
- **Cap:** at most 80% of the active shadow fleet may be in the adapted state
  at once. After that, no further hull adapts. A fleet that never changes
  identity and never transmits is unsolvable, and the comparison between
  methods would stop meaning anything.

A caught hull cannot adapt because it has left the fleet. This is why the rule
is fleet-wide and not inspected-hull-only. The inspected hull is removed, so
there is no "the caught hull changes its behaviour" state.

### 3.1.1 Why adaptation acts on history, not on the future rate

The measured churn rate is 0.65 new MMSIs per hull-year, which is 0.00178 per
hull-day. Over 30 days that is 0.053 new MMSIs per hull, or about 2.7 across
the whole 50-hull shadow fleet. Multiplying the future rate by 0.30 changes
that by about 1.9 events over the whole run. A within-run count of new MMSIs
is therefore indistinguishable from zero, and it cannot be the feature the
churn rule uses.

The churn rule ranks hulls on their **historical** count of prior identities,
which is what the pilot measured and what a port-state office can actually
see. That count is fixed once a run starts, so the only way adaptation can
erode it is to change what the registry shows. This is also the more realistic
model: an operator that re-registers cleanly does not remove its old history
from the ship registry, but its old names stop being linkable to it.

The consequence is a testable prediction: adapted hulls should lose churn-rule
score within a few days, while a detector that uses fresh AIS evidence (gaps,
track behaviour) should keep working, because going dark is the other side of
the trade. If churn-rule precision does not fall measurably by day 10 in a
drift run, the adaptation is inert. That is a result to report, not something
to fix by turning parameters until the expected pattern appears.

### 3.2 Defaults and rationale

All values in this table are **defaults and assumptions**. None is measured.

| Parameter | Default | Rationale |
|---|---|---|
| `p_adapt` | 0.20 | One catch in five reaches each surviving hull. High enough to create drift within a run, low enough to leave some hulls catchable |
| `delay_days` | 2 | Behaviour change and re-registration are not instant. Also separates cause and effect in the logs |
| `visible_history_multiplier` | 0.30 | The churn rule reads the registry history, so hiding means showing fewer prior identities. The name is a working title; the semantics are what matter |
| `ais_off_prob_multiplier` | 2.0 | The alternative to a clean history is going dark. Doubling the gap rate moves evidence from churn to gaps, which may help a gap-based scorer. That is a known asymmetry, reported rather than corrected |
| `persistent` | true | Drift should accumulate over 30 days, not wash out. Simpler to explain and to analyse |
| `max_adapted_fraction` | 0.80 | Keeps the task solvable and every method comparable |

**Identifying drift.** Because adaptation triggers on any catch, every method
sees it. It is part of the environment, not a treatment of one method. On the
development seeds, every method is also run with adaptation switched off. The
drift effect is the difference between the on and off arms at the same seed,
which separates a real drift from the day-to-day trend caused by the cooldown.

The design intent is that the churn rule loses most of its signal within about
a week of regular catches, while a catch rate above random remains possible.
This is a prediction, not an assumption: it is checked against the measured
churn-rule precision by day (Section 3.1.1), and the adapted-fraction
trajectory is reported. With `p_adapt = 0.20` per day, fleet-wide and
cumulative, roughly half the uncaught shadow fleet is adapted by day 5 and the
80% cap is reached around day 8.

### 3.3 Config sketch

```yaml
inspection:
  caught_shadow_action: remove_and_replace
  replacement_delay_days: 1
  replacement_warm_start: true
  clean_turnover: matched         # proposed 13 Dec 2026, Section 1.2
  clean_cooldown_days: 7          # measured baseline in Section 1.3
  shadow_cooldown_days: 0        # caught hulls leave before they could return
  invalid_plan_fallback: scorer_top_k

adaptation:
  enabled: true
  trigger: any_shadow_catch
  p_adapt: 0.20                      # assumption
  delay_days: 2                      # assumption
  applies_to: uncaught_shadow_fleet  # fleet-wide, not inspected hull
  visible_history_multiplier: 0.30   # assumption
  ais_off_prob_multiplier: 2.0       # assumption
  persistent: true
  decay_half_life_days: null
  max_adapted_fraction: 0.80
```

The schema names may change during implementation. The semantics above may
not: a change to what adapts, when, or by how much is a design change and must
be recorded in the plan's change log.

*Clarification (Dec 2026, issue #24).* The text above cannot be applied
literally in one place; the code (`simulator_world`) follows these readings,
proposed in `docs/decisions.md` D35.

- **Visible history.** A hull's prior identities are published as
  back-dated AIS before it enters (Section 1.2), so by the time a day-0
  hull adapts its history is already stored and cannot be hidden. History
  can only be hidden when it is published, which during a run is a shadow
  newcomer's entry. A shadow newcomer therefore enters adapted with
  probability equal to the share of the shadow hulls in service that show
  adapted behaviour on its entry day (the operators it joins have learned),
  within the cap, drawn from a stream keyed on the seed and the newcomer. An
  adapted newcomer publishes each prior identity independently with
  probability 0.30 and always its current one, and has the doubled gap
  probability from its entry day. A day-0 hull that adapts gets the gap
  effect only. In the simulator a prior identity is a prior MMSI; names and
  flags do not change (Section 4.2 clarification), so there is nothing else
  to hide.
- **Compliance stream.** Thinning also changes what the compliance stream
  sees. An adapted newcomer's entry hand-over is from its last kept prior
  MMSI, and there is none if no prior is kept, so there is then no coupled
  entry event. A true registry hint can only name a kept prior.
- **Gap probability.** "The daily probability of an AIS-off gap" is the
  probability of at least one gap on a hull-day in the gap model; it is
  multiplied by 2.0, capped at 1, and the gap count on a gappy day and the
  gap lengths stay as measured (D25). `ais_off_prob`, the per-report no-fix
  loss, is unchanged.
- **Draws and order.** Each candidate's draw is keyed on the seed, the day
  and the hull, so it does not depend on which other hulls are candidates.
  The draw happens at the end of day d, after the caught hulls have left.
  Candidates are taken in IMO order, so which hulls adapt once the cap is
  reached is deterministic.
- **Cap.** The active shadow fleet is the shadow hulls in service at the
  start of the day (`active_shadow_count`; for a newcomer, the shadow hulls
  in service plus those entering that day). That is S under the default
  one-day replacement delay, and fewer while replacements are pending under
  a longer one (Section 1.2). Hulls in service that have adapted count
  against the cap, including those whose change shows only from a later
  day; a caught adapted hull has left and frees its place.
- **Config keys.** Flat, like the inspection keys (D16):
  `adaptation_enabled` (true), `adapt_prob` (0.20), `adapt_delay_days` (2),
  `adapt_visible_history_multiplier` (0.30), `adapt_gap_multiplier` (2.0),
  `adapt_max_fraction` (0.80). `trigger`, `applies_to`, `persistent` and
  `decay_half_life_days` are not keys, because the rule allows one value for
  each.
- **Hidden log.** The daily counts gain `adapted_hulls`, the hulls in
  service that show adapted behaviour that day, for the evaluation only.
  Nothing published says which hulls adapted.

---

## 4. Signal strength and the negative control

### 4.1 Why this exists

The agent can only beat the scorer through information the scorer cannot use:
free text (names, registry notes) and timing links between the AIS stream and
the compliance stream. The team controls how much such information the
simulator contains. If it is strong, the agent looks good. If it is absent,
the agent cannot win. A single result at one arbitrary strength would say more
about our settings than about the agent.

So signal strength is an explicit parameter, we sweep it, and we report the
agent's gain as a function of it. The zero-signal case is a negative control.

### 4.2 Two channels

Both parameters are in [0, 1] and are **assumptions**. Neither is measured in
real data: we do not know how much label information real ship names or event
timing carry.

| Parameter | What it controls | At 0 | At 1 |
|---|---|---|---|
| `text_signal` (s_text) | Share of shadow hulls whose name or registry note carries a **true** prior identity (a previous name token, a real prior MMSI, or an explicit re-registration remark) | No shadow hull carries a true hint | Every shadow hull carries a true hint |
| `coupling_signal` (s_couple) | Share of shadow hull identity changes (MMSI, name, flag) that also produce a matching compliance event within 1 day | Event timing is independent of identity changes for both groups | Every shadow identity change has a matching event within 1 day |

To keep text from being a perfect detector, 5% of **all** hulls (shadow and
clean) carry a generic registry remark drawn from the same template pool. That
remark is label-independent: it looks the same in both groups and names no real
prior identity. Matching compliance events are drawn per **hull-day** for both
groups at the same base rate of 5%, not per identity change. Defining the rate
per identity change would make it label-correlated, because shadow hulls change
identity more often. The s = 0 check includes asserting that label-blind event
counts do not differ between the two groups.

At s = 0 neither channel gives shadow hulls more label information than clean
hulls: text remarks are generic for both groups, and event timing is
independent of identity changes for both groups. At s = 1 both channels are
strong. Any intermediate value is linear in the probability that a shadow hull
carries the tell.

*Clarification (Dec 2026, issue #13).* The text above left some points open;
the code (`simulator_compliance`) follows these readings.

- The 5% per hull-day is the rate of every compliance event, of every type,
  for both groups: about 50 events a day at N = 1000. Listings are drawn the
  same way, so at s = 0 the compliance stream carries no label information.
- An identity change is a hand-over to a new primary MMSI that AIS shows
  during the run: MMSI churn, and a newcomer's hand-over on its entry day,
  shadow replacement or clean newcomer alike (Section 1.2). The hand-over at
  day 0 that ends every day-0 hull's warm-start history is not one: it marks
  where the data starts, not a change at that moment, and coupling it would
  put an event on day 0 for nearly every shadow hull. Names and flags do not
  change in the simulator yet.
- A hull draws compliance events only while it is in the fleet: none before
  it enters, none from the day a retired clean hull leaves, none after a
  caught hull's catch day. An event that happened earlier may still be
  published after the hull has left.
- The matching event is one of the hull's events at the 5% per hull-day
  rate, not an extra one. With probability s_couple a shadow identity change
  gets an event, drawn like any other (same type mix and identifier rules)
  and published within 1 day of the change, and the hull's chance of an
  event on each of the W = 20 days from the change (1 / 5%) is lowered by
  s_couple / W. Expected events per hull-day therefore stay at 5% for both
  groups at every s: the coupling changes when a shadow hull's events
  happen, not how many. A hull that leaves, or a run that ends, within W
  days of a change keeps the matching event without the full reduction.
- A hull's registry remark is carried in the note of every compliance event
  about it, so the system learns it with the hull's first event. A true hint
  names one of the hull's real prior MMSIs; a shadow hull with no prior MMSI
  gets the re-registration remark that names no identity, which is also in
  the generic pool. A generic remark fills the same templates with an MMSI
  that is none of the hull's identities.

### 4.3 Sweep

Run every method at four strengths:

| Sweep value | s_text | s_couple | Purpose |
|---|---|---|---|
| 0.00 | 0.00 | 0.00 | Negative control: no usable text or coupling signal |
| 0.25 | 0.25 | 0.25 | Weak signal |
| 0.50 | 0.50 | 0.50 | Moderate signal, the default reporting point |
| 1.00 | 1.00 | 1.00 | Strong signal, the best case for the agent |

If time allows, add the two off-diagonal corners (s_text = 0, s_couple = 1) and
(s_text = 1, s_couple = 0) to attribute a gain to one channel. These are
optional and are reported separately, not used as the main result.

### 4.4 Gain and negative control

For a strength s, let G(s) be the mean paired difference between the agent's
primary metric and **the scorer's** primary metric at the same s, with a 95%
interval. The scorer is the pre-specified comparator because it is the
deployable method and it already contains the churn features, so beating it is
the stronger claim. The churn rule is reported alongside as a second,
descriptive comparator.

An earlier draft chose the higher of the two baselines on development seeds.
That is dropped. With 5 development seeds and a per-seed standard deviation of
about 4 catches, picking the maximum guesses wrong about half the time when the
two are equal, and it biases the comparator upward by about 1 catch. Fixing one
comparator in advance removes that. The headline result is the curve G(s) over
the four values, not one number.

A secondary contrast is fixed before the run: the same comparison restricted to
days 1 to 10, before adaptation has had time to spread. The text channel is a
static hull property and is not reduced by adaptation, while the baselines'
churn features are. Without the early window, a 30-day gain could come from
that asymmetry rather than from a better decision on any given day.

At s = 0 the agent has no information the scorer lacks. The expected gain is
zero or negative. Predefined rule: if the 95% paired interval of G(0) lies
entirely above 0, stop and investigate before reporting any positive gain at
another strength. A positive zero-signal result is evidence of a simulator
leak, an evaluation bug, tuning on evaluation seeds, or a better decision rule
over the same features, and the audit has to say which one it was. It is not
fatal by itself.

The control is not very powerful. Ten seeds detect a leak of about 1 catch per
20 inspections 80% of the time, but a leak of 0.5 catches only about 30% of the
time. We report that limit rather than describing the control as a guarantee.
As an extra check, if G(0) is positive, the agent is rerun with the text and
coupling channels replaced by scrambled versions, to separate a leak from a
better ranking rule.

### 4.5 Limitation, stated plainly

A gain at s = 1 is evidence that the agent can use text and cross-stream
coupling **when they exist in the simulator**. It is not evidence about the
real world, because we have not measured those strengths in real data. The
zero-signal control bounds the claim from below, and the sweep shows how the
claim depends on a setting we chose. The result must be reported this way in
the final document, not as a single headline number.

---

## 5. Calibration stance

Calibrate the simulator to **measured marginal rates**, not to the ordering of
the pilot baselines.

Set or fit from data:

- MMSI churn: 0.65 new MMSIs per vessel-year for shadow hulls, 0.18 for other
  hulls (pilot measurement).
- Two active MMSIs for the same hull in 15 to 20% of hulls (pilot
  measurement).
- Missing fields from one day of Danish AIS (26 Feb 2025, Class A/B vessel
  reports): draught 20.5%, navigational status 8.8%, cargo type 83.5%, IMO
  36.9%.
- AIS gap rates, gap lengths and position jump rates: measured on the same
  day of Danish AIS with `scripts/analysis/measure_danish_ais_noise.py`
  (figures in `docs/evidence_log.md`). Gaps over 15 minutes occur in 0.070%
  of consecutive-report transitions, with median length 29.7 minutes, 90th
  percentile 135.6 and 99th percentile 550.3. Implied speeds over 60 knots
  occur in 0.123% of transitions, mostly GPS scatter over one to five
  seconds. `scripts/analysis/fit_ais_noise_model.py` turns these into the
  simulator's noise parameters (decisions D24 to D26):
  - **Gaps** are drawn per hull-day in continuous time, independently of
    `messages_per_hull_per_day`: a negative binomial number of gaps (mean
    2.144 per hull-day, dispersion 0.218) and a length for each from 14
    quantile knots of the measured lengths, placed without overlap inside
    the day. A scheduled message inside a gap is not sent and the hull keeps
    moving. At 20 messages per hull-day about 43% of gaps hide at least one
    message; the rest are invisible at that cadence, as a short outage would
    be to a coarse receiver.
  - **Position jumps** are displaced reports: 263 jumps over 1 km per 9.32
    million transitions (`position_jump_prob` 2.82e-5), each moving one
    report a measured distance in a random direction. GPS scatter under
    1 km is not modelled.
  - The no-position-fix rate (0.63% of reports) sets `ais_off_prob`, kept
    as a residual per-message loss, not as the gap model.
  - These are measured on clean traffic and shared by shadow and clean
    hulls; the only group difference in going dark is the adaptation
    multiplier of Section 3.1, an assumption, which multiplies an adapted
    hull's daily probability of at least one gap (decision D25).

**Warm start (assumption).** Section 1.2 requires day-0 hulls and replacement
hulls to carry an identity history drawn from the same distribution, but the
pilot data cannot say what that distribution is: it gives a rate, not ages.
The simulator therefore samples an age uniformly between 1 and 14 years (the
AIS era), draws the number of prior MMSIs from a Poisson distribution at the
hull's per-year churn rate over that age, and gives each retired identity four
AIS messages spread across its active window, ending at day 0. Both the age
bounds and the message count are assumptions, marked as such in
``config/simulator.yaml``; the churn rates are the measured input.

The warm start is checked against the pilot's full-history churn AUC. The
pilot recorded 0.84 for MMSI churn (Section 1 of the plan). The time split
backtest (``docs/backtest/``) reproduces that 0.84 with the per-year rate,
not the count: over full history the count scores 0.90. (Corrected 8 Dec
2026: this paragraph used to call the 0.84 the pilot's churn count.) With the
warm start, the churn count computed from history alone on day 0 gives 0.851
on evaluation seed 2001. That is close to the full-history rate figure and
below the full-history count figure, so the comparison compares a count with
a rate and does not by itself show that the sampled history distributes churn
the way the pilot measured it. Which reference the warm start should be
checked against is an open item in ``docs/decisions.md``; no parameter has
been changed because of it. This is a calibration check on the *simulator*,
not a claim that the rule predicts anything: the prospective figure for the
same rule is 0.56 to 0.62.

The pilot catch figures (random 1.0, churn rule 12.5, scorer 9.4 per 20
inspections) are a **plausibility range only**. Three reasons:

1. The pilot is a single-day snapshot: one top-20 list on a freshly drawn
   fleet. The main metric averages 30 days in which caught hulls are removed
   and replacements enter warm-started, so the shadow pool itself stays
   constant. What changes is the eligible mix: the clean cooldown lifts the
   shadow share among eligible hulls only slightly, from 5% to about 5.6% by
   day 30, which makes later days marginally easier. Expect the 30-day averages to differ from the
   pilot for both reasons, and read the measured random baseline (about 1.1
   per day, Section 1.3) as the floor, not 1.0.
2. The pilot was small. The paired top-20 difference between the churn rule
   and the scorer was -2.8, with a 95% interval of -7 to +1. The ordering is
   not established.
3. Tuning to an ordering turns a test into a fit: the simulator would be
   built so that one baseline wins, which is the thing the experiment is meant
   to test.

Do not tune any parameter to reproduce 12.5, 9.4, or the claim that the churn
rule beats the scorer. After calibration, check only that the figures are in
the same broad range (single digits to low teens on day 1) and that neither baseline catches almost all or almost none of the
shadow hulls. Record the calibration run and the measured marginals next to the
config.

---

## 6. Random seeds and paired analysis

### 6.1 Seed sets

| Set | Seeds | Count | Use |
|---|---|---|---|
| Development | 1001 to 1005 | 5 | Prompt tuning, threshold choice, scorer training, debugging, any exploratory run |
| Evaluation | 2001 to 2010 | 10 | Main experiment and all reported results. Nothing else |

Rules:

- Both lists are fixed before the main experiment and recorded in the config
  and in the results files.
- The sets are disjoint. Evaluation seeds are never used to choose a prompt, a
  threshold, a baseline, a signal strength or a simulator setting. Development
  seeds are never reported as evaluation results.
- One base seed per run derives all simulator randomness, the adaptation
  draws and the LLM sampling seed. The base seed is stored with the run.
- Every method and every signal strength is run on every evaluation seed. The
  same initial fleet (same hulls, same day-0 identities) and the same
  exogenous random draws are used within a seed; the signal strength changes
  the text and event content, not the hull list. Methods diverge after day 0
  because they catch different hulls, so pairing removes only part of the
  between-seed variance.
- No evaluation seed is dropped or replaced after seeing its result. If a run
  crashes for technical reasons, rerun the same seed and log the rerun.
- The agent runs at temperature 0. vLLM batching can still cause small
  differences between runs, so the seed is a label for the run, not a promise
  of bit-identical output. We do not rerun seeds to pick a better result.

### 6.2 Paired differences and confidence interval

For evaluation seed i, with the same estimator and the same signal strength:

```
d_i = P_agent,i - P_scorer,i
```

where P is the primary metric from Section 2 and the scorer is the
comparator fixed in Section 4.4. Report the mean difference

```
d_bar = (1 / n) * sum(d_i),  n = 10
```

and the 95% paired t-interval:

```
d_bar +/- t(0.975, 9) * sd(d_i) / sqrt(n)
```

with 9 degrees of freedom and t(0.975, 9) = 2.262. This is a paired t-interval
on the 10 seed-level differences. It is the interval used in the success
criterion.

**Bootstrap check.** Also resample the 10 paired differences with replacement
10,000 times and take the 2.5th and 97.5th percentiles as a percentile
interval. Report it as a diagnostic. It does not veto the pre-registered
t-interval: at n = 10 a percentile bootstrap covers the true value about 90%
of the time, not 95%, so it is slightly anti-conservative near a boundary. If
the two intervals disagree, report both and say so; the t-interval is the one
in the success rule.

**What the interval covers.** It covers variation between seeds on this
simulator version, with this model version and these prompts. It does not cover
uncertainty about the simulator settings, the LLM version or the real world.
Report the 10 seed-level values as well as the summary, so a reader can see the
spread.


### 6.3 Power of the success rule

The earlier formulation asked whether the **lower** end of the 95% interval was
at or above +2. That is a test of H0: the gain is at most +2, dressed up as a
target. If the true gain is exactly +2, it passes about 2.6% of the time.
`scripts/analysis/check_simulator_design.py` computes it:

| True gain per 20 | SD 0.5 | SD 1.0 |
|---|---|---|
| +2.0 | 0.03 | 0.03 |
| +2.5 | 0.80 | 0.30 |
| +3.0 | 1.00 | 0.80 |

The rule used instead, in order of importance:

1. **Primary test.** One-sided superiority against zero: the lower end of the
   two-sided 95% paired t-interval on G(1) from Section 6.2 (equivalently a
   one-sided 97.5% bound, t(0.975, 9) = 2.262) must be above 0. With 10
   seeds this is the strongest claim the design can support. If the SD of the
   paired differences is 1.0, a true gain of +2 passes essentially always
   (about 100%), and a true gain of +1 passes about 80% of the time. A true
   +2 also clears the +1 smallest effect in item 2 about 80% of the time.
   (Corrected 8 Dec 2026: this item used to give about 80% for a true +2,
   which is the figure for +1.) Power depends on the paired SD, which has not
   been measured yet.
   Section 4.4 assumes a per-method seed SD of about 4 catches; if the
   paired SD were that large, a true +2 would pass only about 29% of the
   time. The paired SD is estimated on the development seeds before E6
   starts.
2. **Smallest effect of interest.** Pre-registered at +1 catch per 20
   inspections. If the interval excludes +1 as well, the result is stated as
   large enough to matter. If it does not, the result is reported as a gain
   whose practical size is unresolved.
3. **Stretch target (descriptive).** +2 catches per 20 inspections stays in
   the plan and the report as the size the team expected, with its interval.
   It is not the pass condition.

If the team later wants +2 as the inferential margin, the number of evaluation
seeds has to rise. At a true gain of +2.5 and SD 1.0, 80% power against a +2
margin needs about 34 seeds, which is more than the available evaluation
budget. Pre-register whichever rule is chosen before any evaluation seed is
run, and do not switch after seeing the result.
