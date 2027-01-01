# ADR-045: Math option forms in checker 1.7.2

- Status: Accepted
- Date: 2027-01-01
- Related: RCA-002, RCA-011, ADR-042

## Context

Checker 1.7.1 accepts a math item only when every option is a number with an
optional unit. Medium objectives M03 (expanded notation), M08 and M09 (plane
figures) have options that are expressions or names. These items can never
pass. M11 items set `unit: m²` but write unitless options, so L02 and M02
fail. The USD 0.10 test on 2026-12-31 made 2 questions in 50 calls.

## Decision

1. **Expression options.** When an option is not a number but contains an
   arithmetic operator between digits, the checker evaluates it exactly with
   `cr_math.evaluate` ("1 000" is read as 1000). M02 and M03 then apply as
   before: values must be distinct and only the key may equal the expected
   value.
2. **Non-numeric options.** When no option is numeric (figure names,
   properties), the checker returns M04 `warn` and `math_proven = false`.
   The item passes only if the independent blind solve agrees with the key
   (RCA-002). Mixed numeric and non-numeric options still fail M02.
3. **Spec unit.** When `subject_checks.math.unit` is set and every option is
   a bare number, the checker adds the unit to each option text before L02
   and M02 run. The student sees "30 m²". Mixed options are not changed.

## Consequences

- Replay of 487 stored math rejections: 161 now pass the math checks
  (medium 49 of 196). Most still need the blind solve, because their
  operands are not in the item text.
- No rule is weaker for numeric items. Wrong keys still fail M03.
- Tutor review stays mandatory for every item.
