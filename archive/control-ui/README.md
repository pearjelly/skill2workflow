# Control dashboard before the workspace migration

This directory preserves the previous static control dashboard and the browser
fixtures that exercise its state model. Current browser assets and tests live
in `web/`. Released wheels serve `/web/control.html` as an entry point to the
unified workspace. The previous dashboard and these fixtures are excluded from
the installed package.
