# Design System Document: SCADA Monitoring & Control

## 1. Overview & Creative North Star: "The Tactical Observer"
The "Tactical Observer" is the Creative North Star for this design system. In a high-stakes SCADA (Supervisory Control and Data Acquisition) environment, the UI must transcend typical dashboard aesthetics to become a high-performance instrument. 

We move away from "software-as-a-service" templates and toward "aerospace-grade" precision. The layout breaks the traditional grid through **Intentional Asymmetry**—where critical monitoring streams occupy dominant visual real estate while control panels are tucked into sophisticated, nested sidebars. We utilize **Tonal Depth** to ensure that in a dark environment, the user’s eye is drawn only to what is changing, creating a calm "dark cockpit" experience that prioritizes rapid cognitive processing.

---

## 2. Colors: Tonal Precision & The "No-Line" Rule
The color palette is engineered for a low-light industrial environment. High-contrast alerts sit atop deep, layered neutrals to ensure zero ambiguity during critical failures.

### Surface Hierarchy & Nesting
To achieve a premium, custom feel, we prohibit 1px solid borders for sectioning. Boundaries are defined solely through **Surface Nesting**:
*   **Base Layer:** `surface` (`#050A0F`) – The "infinite" background, derived from our neutral base.
*   **Sectioning:** `surface_container_low` – Primary workspace areas.
*   **Component Housing:** `surface_container` – Used for data cards and control modules.
*   **Active Interaction:** `surface_container_highest` – Used for active states or hovered elements.

### The "Glass & Gradient" Rule
While the system is data-dense, we inject "soul" through subtle textures.
*   **Glassmorphism:** For floating control overlays or tooltips, use `surface_container` at 80% opacity with a `20px` backdrop-blur.
*   **Status Gradients:** Main status indicators should use a subtle linear gradient. For example, a "Normal" status isn't just a green dot; it’s a subtle transition from `secondary` (`#10B981`) to `secondary_container` to give the UI a tactile, illuminated feel.

### Status Tokens
*   **Normal:** `secondary` (`#10B981`) – High visibility against dark backgrounds.
*   **Warning:** `tertiary` (`#F59E0B`) – For non-critical caution.
*   **Alarm/Error:** `error` – Reserved strictly for system failures.

---

## 3. Typography: Data Density & Authority
We utilize **Inter** across all scales (Headlines, Body, and Labels). Its neutral, technical character allows for high legibility in condensed data tables.

*   **Display (Display-LG to SM):** Used for massive, "at-a-glance" metrics (e.g., total power output). These should be tracked slightly tighter (-2%) to feel more authoritative.
*   **Headlines & Titles:** Use `title-lg` (`1.375rem`) for panel headers. These serve as the "anchor points" for the user's eye.
*   **Data Labels (Label-MD to SM):** The workhorse of the SCADA system. Use `label-sm` (`0.6875rem`) in `on_surface_variant` for unit descriptors (e.g., "kW/h", "PSI").
*   **Body:** `body-md` (`0.875rem`) for system logs and descriptions.

---

## 4. Elevation & Depth: The Layering Principle
We reject the "Drop Shadow" in favor of **Tonal Layering**, supported by a **Moderate (Level 2)** roundedness and **Normal (Level 2)** spacing.

*   **The Principle:** Depth is achieved by "stacking." A `surface_container_highest` card placed on a `surface_dim` background creates a natural lift.
*   **Geometry:** Elements use a **moderate corner radius** to balance technical precision with modern UI ergonomics.
*   **Spacing:** Layouts utilize **standard white space** to ensure clear separation of high-density telemetry without feeling cramped.
*   **The Ghost Border:** For accessibility in data tables, use the `outline_variant` at **15% opacity**. It should be felt, not seen.

---

## 5. Components: Tactical Instrumentation

### Data Tables (The Grid)
*   **Rule:** No vertical dividers. Use `surface_container_low` for alternating row stripes.
*   **Header:** Fixed `surface_container_high` with `title-sm` typography.
*   **Cells:** Right-aligned numeric data to ensure decimal points align for rapid scanning.

### Control Panels (The Command Center)
*   **Housing:** Use `surface_container_lowest` to create a "sunken" feel for physical toggles.
*   **Switches:** When `ON`, use `primary_container` with a subtle outer glow (0px 0px 8px `primary`).

### Status Cards
*   **Style:** Avoid borders. Use a `4px` vertical accent bar on the left edge using the status color (`secondary`, `tertiary`, or `error`).
*   **Content:** Large `headline-sm` value followed by a `label-sm` descriptor.

### Primitive Interaction Elements
*   **Buttons:** 
    *   *Primary:* `primary` (`#007AFF`) background with `on_primary` text. Border-radius is set to moderate (Level 2).
    *   *Secondary:* Ghost style with `outline` token at 20% opacity.
*   **Input Fields:** `surface_container_highest` background, no border, with a `2px` `primary` bottom-border active indicator.
*   **Chips:** Use for filtering machine types. High roundedness (`full`) to contrast against the moderate, rectangular data grid.

### SCADA-Specific: The "Spark-Trend"
*   Small, simplified line charts embedded within data rows. Use `primary` for the stroke and a 5% opacity `primary_container` fill below the line.

---

## 6. Do’s and Don’ts

### Do
*   **Do** use `surface_container` variations to group related telemetry data.
*   **Do** ensure all "Error" states use the `error` token on top of `error_container` for maximum visual urgency.
*   **Do** maintain **Level 2 spacing** to keep complex control panels breathable.
*   **Do** use "Ghost Borders" (low opacity `outline_variant`) only when content is so dense that tonal shifts fail.

### Don't
*   **Don't** use 100% opaque white borders or dividers; it creates visual "noise" that fatigues the operator.
*   **Don't** use sharp (0) or pill-shaped (3) corners for primary containers; stick to the **Moderate (2)** system standard.
*   **Don't** use bright colors for static labels; keep them in `on_surface_variant` to let the real-time data be the star.
*   **Don't** use standard "drop shadows" on cards; use tonal shifts instead.