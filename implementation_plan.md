# Implementation Plan: Documentation Update

Status: done — `gaps.md` records the per-guide audit (running-apps,
titles, toolbox, architecture and development guides all carry the
Disktracker/Filer sections and examples).  Kept for history.

## Objective
Update documentation to include Disktracker and Filer support, ensuring all guides reflect current capabilities.

## Priority 1: User-Facing Guides
- **running-apps.md**: Add sections for Disktracker (`.dtc`) indexing and Filer (`--filer`) navigation. Provide concrete usage examples.
- **titles.md**: Add columns or sections tracking compatibility with Filer-based workflows.

## Priority 2: Technical/Developer Guides
- **toolbox.md**: Audit File Manager section for new Disktracker/Filer API integrations.
- **architecture.md**: Document Filer's integration with nested image/archive handling and Disktracker's indexing pipeline.
- **development.md**: Define test coverage requirements for Filer/Disktracker workflows (e.g., automated index creation, nested navigation).

## Priority 3: Final Audit
- Review all usage examples in existing files to maintain consistency with the new capabilities.
