// Compatibility command for serve_investigation_fixture.py's default output.
process.env.PAPER_INVESTIGATION_FIXTURE_OUTPUT ||= '.runtime/internal-research-browser-20261108';
require('./embedded-investigation-browser.cjs');
