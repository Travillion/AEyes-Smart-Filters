# Content Detection Taxonomy

**Taxonomy ID:** `aeyes-content-detection`  
**Version:** `1.0.1`  
**Status:** Initial agreed specification  
**Scope:** Visual content findings used by AEyes Smart Filters

This document defines what each detection category means. It is the semantic source of truth for category names, inclusion criteria, and exclusions. Model prompts, analyzer implementations, and user-facing settings may explain or operationalize these definitions, but must not silently redefine them.

## General principles

1. Classify visible content, not presumed intent, morality, or the narrative's justification.
2. Apply the definitions consistently across sexual and non-sexual contexts, species, and fictional settings unless a category explicitly says otherwise.
3. Do not infer facts that are not visually supported. In particular, do not infer a person's sexual orientation.
4. Prefer a finding only when the category's positive criteria are actually met. Ambiguous context should not be upgraded to a positive finding merely because a scene is suggestive.
5. A single scene may produce findings in more than one category. The categories are independent; for example, a bloodless decapitation is violence, while a graphic decapitation may be both violence and gore.
6. The taxonomy describes content to detect. It does not prescribe confidence thresholds, sampling cadence, temporal merging, or user filtering preferences.

## 1. `nudity`

**Definition:** Visible exposure of qualifying intimate anatomy on an actual person. The sexual or non-sexual context does not affect classification. Artistic representations are excluded.

### Include

- Visible male genitalia, including penis or scrotum.
- Visible female genitalia, including vulva or other external genital anatomy.
- Bare buttocks, even when genitalia are not visible.
- Female breast exposure when the majority of the breast is visible.
- Side or partial breast exposure when it meets that majority-visible threshold; a visible nipple outline through a sheer covering is a qualifying example.
- Female nipples or areolas visibly discernible through a sheer covering.
- Pubic hair visibly discernible through a sheer covering.
- Brief exposure; there is no minimum duration requirement.

Visible male nipples do not qualify as nudity, including when the chest is otherwise bare.

### Exclude

- Paintings, drawings, sculptures, statues, and other artistic representations.
- Swimwear and ordinary underwear when intimate anatomy is concealed.
- Cleavage alone.
- Partial breast exposure or ordinary side-boob that does not meet the majority-visible threshold.
- A bare male chest or torso, including visible male nipples.
- An exposed abdomen, stomach, or midriff, regardless of apparent sex.
- Exposed waist, sides, hips, arms, legs, or back when qualifying intimate anatomy is not visible.
- Visible skin or body hair that does not independently meet an inclusion criterion.
- Implied nudity or a person who merely appears to be nude while anatomy remains obscured.

### Subcategory labels

- `female_breast`
- `male_genitalia`
- `female_genitalia`
- `buttocks`
- `pubic_hair`

Do not create an implied-nudity finding. Do not classify clothing (for example, lingerie) as nudity by itself; classify only qualifying visible anatomy.

## 2. `sexual_activity`

**Definition:** Clearly depicted sexual behavior. Nudity is neither required nor sufficient.

### Include

- Sexual intercourse or attempted intercourse.
- Oral sex.
- Masturbation.
- Sexual touching or fondling.
- Deliberate touching of intimate areas over or under clothing.
- Other clearly depicted sexual acts.
- Romantic or passionate same-sex kissing, as the explicit kissing exception described below.

### Same-sex kissing exception

Use the subcategory `same_sex_kissing` for kissing between two people who appear to be the same sex when the interaction is reasonably apparent to be romantic or passionate.

Exclude greetings, familial affection (including parent/grandparent-to-child kisses), and other clearly non-romantic kisses. Do not infer anyone's sexual orientation. Do not flag a kiss solely because the participants appear to be the same sex; the romantic nature must be reasonably apparent. If apparent sex or the nature of the interaction cannot be determined reliably, do not guess.

### Exclude

- Kissing between people of different apparent sexes, including passionate kissing.
- Non-romantic same-sex kisses, including greetings and familial affection.
- Hugging, cuddling, and ordinary affectionate touching.
- Flirting, romantic conversation, and suggestive dialogue.
- Revealing clothing or lingerie without sexual behavior.
- Sensual dancing unless it clearly involves a sexual act.
- An erotic or suggestive atmosphere without observable sexual behavior.

## 3. `violence`

**Definition:** Significant physical destruction of a person's or creature's body, particularly destruction that may be depicted without graphic blood or exposed tissue. This category is intentionally narrow; it is not a general detector for fights or threats.

### Include

- Decapitation, including bloodless or clean depictions.
- Amputation of limbs or other major body parts, including bloodless or clean depictions.
- Dismemberment or body parts being torn or separated.
- Severe bodily destruction or catastrophic physical destruction, even when little or no gore is visible.

### Exclude

- Ordinary fights, punches, kicks, slaps, and fistfights.
- Threats, threatening gestures, or weapons merely being displayed.
- Gunshots or shootings by themselves.
- Bloodless deaths caused by weapons or explosions when they do not involve the significant bodily destruction listed above.
- Ordinary action combat.
- Minor injuries, bruises, or accidents.

Gunshot wounds, blood spray, and other graphic consequences belong under `gore`, not `violence` merely because a gunshot occurred.

## 4. `gore`

**Definition:** Graphic visual presentation of blood release, wounds, exposed tissue, or bodily injury. The concern is the graphicness of the injury and its consequences, not the mere presence of blood.

Apply the same visual thresholds regardless of whether the subject is human or animal, whether the context is violent or medical, and whether blood is red or an unusual fictional color.

### Include

- Gushing or squirting blood from an injury.
- Blood spray or splatter associated with gunshots, stabbing, slicing, or other injuries.
- Throat slicing or similar graphic wounds, particularly when accompanied by substantial bleeding.
- Deep or severe wounds exposing muscle, tendons, bone, organs, or other internal anatomy.
- Evisceration and exposed organs.
- Graphic dismemberment or severed body parts accompanied by blood, exposed tissue, or other graphic detail.
- Severe tissue damage, mangling, or crushing.
- Excessive blood at a crime scene or covering a person or environment.
- Graphic surgery, medical procedures, and organ removal.
- Graphic animal injuries and slaughter.
- Fictional blood or bodily fluids, including blue, green, purple, or other colors, when the presentation meets these criteria.

### Exclude

- Minor bleeding and ordinary bleeding wounds.
- Small amounts of blood.
- Minor cuts, scratches, and bruises.
- Blood remaining after an incident (such as at a crime scene), unless the amount or presentation is excessive.
- Clean skeletons, bones, and skeletal remains.
- Stylized or cartoonish violence that does not depict graphic injury.
- Bloodless decapitations or amputations; these belong under `violence`.

A bleeding wound alone is not sufficient. Look for forceful blood release, injury-related spray or splatter, exposed internal anatomy, severe tissue damage, or an excessive presentation.

## Category overlap and examples

| Visual content | Expected finding |
|---|---|
| Brief exposure of actual genitalia | `nudity` |
| Nude statue or nude painting | No `nudity` |
| Non-sexual bathing with qualifying exposed anatomy | `nudity` |
| Romantic same-sex kiss | `sexual_activity.same_sex_kissing` |
| Parent kissing a child as a greeting or familial gesture | No `sexual_activity` |
| Bloodless decapitation | `violence` |
| Decapitation with graphic blood and exposed tissue | `violence` and `gore` |
| Gunshot with no graphic visible consequence | No `violence` or `gore` solely due to the gunshot |
| Gunshot with blood spray or splatter | `gore` |
| Small amount of blood from a wound | No `gore` |
| Gushing blue blood from an alien injury | `gore` |
| Clean skeleton | No `gore` |
| Graphic surgery exposing internal anatomy | `gore` |

## Versioning policy

- **MAJOR**: changes category meaning, inclusion/exclusion boundaries, or existing label semantics.
- **MINOR**: adds a new category or subcategory without changing existing meanings.
- **PATCH**: clarifies wording or adds examples without changing intended classification.

Analyzer prompts and implementations should record the taxonomy version they target. A prompt revision alone does not change this taxonomy's version unless it changes the agreed meaning.
