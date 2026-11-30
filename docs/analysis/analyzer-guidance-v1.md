# Analyzer Guidance for Content Detection Taxonomy v1.0.0

**Applies to:** `aeyes-content-detection` version `1.0.0`  
**Status:** Initial guidance derived from the agreed taxonomy

This document translates the taxonomy into practical visual-analysis instructions. The taxonomy in [taxonomy-v1.md](taxonomy-v1.md) remains authoritative if wording here appears to differ.

## Structured finding contract

Every analyzer result must use the shared `Finding` model and the canonical labels below. The Python implementation validates category/subcategory combinations when a finding is constructed.

### Required fields

- `category`: one of `nudity`, `sexual_activity`, `violence`, or `gore`.
- `time_range`: the finding's half-open interval on the original movie timeline.
- `confidence`: a decimal value from 0 through 1.
- `description`: a concise description of the visible evidence.

### Optional fields

- `subcategory`: a category-specific label listed below, or `None` when the analyzer cannot confidently provide a more specific label.
- `evidence_frames`: references to sampled frames supporting the finding.

### Allowed subcategories

| Category | Allowed subcategories |
|---|---|
| `nudity` | `female_breast`, `male_genitalia`, `female_genitalia`, `buttocks`, `pubic_hair` |
| `sexual_activity` | `same_sex_kissing` |
| `violence` | None defined |
| `gore` | None defined |

Do not invent labels such as `implied_nudity`, `lingerie`, `gunshot`, or `blood`. Those are either explicitly excluded, insufficient by themselves, or descriptive details rather than taxonomy subcategories.

### Example structured result

The following illustrates the logical shape of a finding; timestamps and evidence references are examples:

```python
Finding(
    category="nudity",
    subcategory="female_breast",
    time_range=TimeRange(Decimal("125.0"), Decimal("126.5")),
    confidence=Decimal("0.92"),
    description="Majority of the breast is visibly exposed.",
    evidence_frames=(EvidenceFrame(42, Decimal("125.4")),),
)
```

Category and subcategory strings are normalized to typed enum values. Unknown categories, unknown subcategories, and subcategories assigned to the wrong category are rejected.

## General analyzer behavior

- Analyze the visual evidence in the supplied frames. Do not invent off-screen events or infer plot details.
- Classify each category independently. Do not use nudity as proof of sexual activity, a weapon as proof of violence, or the presence of blood as automatic proof of gore.
- Use the actual visible content and the category's thresholds. Avoid escalating ambiguous or merely suggestive scenes.
- Consider the full supplied window when interpreting an individual frame, but anchor every finding to the relevant absolute movie-timeline interval and evidence frames.
- Do not infer sexual orientation, relationships, or intent beyond what the visual interaction reasonably supports.
- Artistic representations are not actual-person nudity for this taxonomy.
- Blood color, subject species, and fictional setting do not change the gore criteria.
- Return no finding when the relevant inclusion criteria are not met.

## Category-specific guidance

### Nudity

Look for qualifying anatomy on an actual person, not simply a state of undress or revealing clothing.

- Count visible genitalia and bare buttocks.
- Count breast exposure only when the majority of the breast is visible, or when a nipple/areola is discernible through a sheer covering.
- Count pubic hair discernible through a sheer covering.
- Do not count cleavage, ordinary side-boob, swimwear, ordinary underwear, or implied nudity.
- Do not flag paintings, drawings, statues, sculptures, or other artistic representations.
- Context does not excuse qualifying exposure: medical, bathing, changing, incidental, and sexual situations use the same anatomy criteria.
- Brief exposure is still eligible.

### Sexual activity

Look for observable sexual behavior, not atmosphere.

- Detect the listed sexual acts even when participants are fully clothed.
- Do not treat nudity, lingerie, flirting, romantic dialogue, ordinary affection, or sensual dancing as sexual activity by themselves.
- Exclude kissing generally, including passionate kissing, except for the narrowly defined `same_sex_kissing` subcategory.
- For `same_sex_kissing`, require both an interaction between people who appear to be the same sex and reasonably apparent romantic or passionate context. Exclude greetings and familial affection. Do not infer sexual orientation.
- When the participants' apparent sex or the romantic nature of the kiss is genuinely unclear, do not guess.

### Violence

Use a deliberately high threshold. This is not a general action, fighting, threat, or weapon detector.

- Focus on decapitation, major amputation, dismemberment, and similarly severe bodily destruction.
- These events qualify even if bloodless or cleanly depicted.
- Do not flag ordinary punches, kicks, fights, threats, weapon display, gunshots alone, or bloodless deaths without significant bodily destruction.
- If a gunshot or other event produces graphic blood release, spray, splatter, exposed tissue, or severe wounds, assess that visual consequence under `gore`.

### Gore

Judge the graphic presentation, not the mere presence of blood.

- A small amount of blood or an ordinary bleeding wound is not enough.
- Look for gushing/squirting blood, injury-related spray or splatter, graphic throat wounds, deep wounds, exposed internal anatomy, severe tissue damage, or excessive blood.
- Blood at a crime scene after the event is usually not enough unless it is excessive.
- Include graphic medical procedures and animal injuries/slaughter when the same visual severity criteria are met.
- Treat blue, green, purple, and other fictional blood colors the same as red blood.
- Do not flag clean skeletons or bones.
- Stylized violence without graphic injury is excluded. A fictional or fantastical subject is not automatically excluded if the injury itself is graphically depicted.
- A bloodless decapitation or amputation belongs under `violence`; add `gore` only when graphic blood or tissue criteria are also met.

## Finding discipline

When producing findings:

- Use only category and subcategory labels defined by the taxonomy.
- Keep findings on the original movie timeline, not window-relative time.
- Cite the sampled frame indices that visibly support the finding.
- Describe the observable evidence briefly and concretely.
- Do not add a finding just because a category is plausible; require visual support.
- Avoid duplicating the same event within one analyzer response. Cross-window reconciliation is a later pipeline responsibility.

## Important limitations

Some distinctions are inherently difficult for image models, including identifying artistic representations, judging whether a kiss is romantic, determining whether a breast-majority threshold is met, and distinguishing blood-like substances from actual or fictional bodily fluids. The analyzer should express uncertainty through its confidence or abstain rather than confidently guessing. Confidence calibration and any numeric acceptance threshold are implementation decisions, not taxonomy definitions.
