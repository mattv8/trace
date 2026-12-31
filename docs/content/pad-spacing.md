# Check pad spacing for PCBWay

Find parts whose pads are too close for PCBWay to keep a solder mask bridge between them. Without a bridge, solder can flow from one pad to the next.

## 1. Describe your order

Open **Checks → Release package**. Under **Manufacturing target**, select **Change…** and choose the **PCBWay** profile. Then set **Process**, **Outer copper weight** and **Solder mask color** to what you plan to order.

![PCBWay manufacturing target form with process, outer copper weight and solder mask color](shot:target)

All three start as **Not decided**, and the target lists the ones still open. They only select which published PCBWay limits apply. They don’t change the board.

Select **Save as new revision**. The pad spacing result belongs to the new revision, so you don’t need to run checks first.

## 2. Read the warning

Open **KiCad checks** and search for `pcbway`. Trace reports one warning for each part, with its closest pads, the limit and the next step. **Other affected pairs** lists the rest.

![PCBWay pad spacing warning in the findings table](shot:pad-spacing)

- **Below minimum**: no published limit for your choices accepts the gap. Choose a mask color the result names. If it names none, ask PCBWay to review the part.
- **Depends on choices**: some limits accept the gap and others don’t. Decide the open choices.
- **Not verified**: PCBWay publishes no limit for your choices, or Trace can’t measure a pad exactly. Ask PCBWay to review the part.

Where a choice can help, select **Open manufacturing target →** in the result.

No warning means that no measured gap is below a published limit that could apply. Trace compares the pads of one part at a time, so check gaps between neighboring parts yourself.

## 3. Record the answer

The warning doesn’t block an automatic package. When PCBWay answers, ask your agent to record it:

```text
Record a decision for pad-spacing-u2 with PCBWay’s reply as the source.
```

It then appears in **Engineering notes** as **Pad spacing for a solder mask bridge**. A changed target or board reopens it. If a change clears the warning, the new revision drops the decision and earlier revisions keep it.

Trace never changes pads or removes a bridge. The `mask_web_narrow` warning is separate: it checks the gap between mask openings, so you can see one without the other.

## Next

- [Review engineering warnings](/docs/review/)
- [Download project files](/docs/files/)
