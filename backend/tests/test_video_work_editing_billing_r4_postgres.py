"""R4/E2 计费口径 (platform retry, free first 换一版) again on PostgreSQL."""

from tests.test_video_work_editing_billing_r4 import (  # noqa: F401  (collected again on PG)
    pricing,
    test_a_free_redo_stays_free_through_its_failure_and_the_users_retry,
    test_batch_redo_charges_only_the_items_past_their_free_redo,
    test_failed_planning_is_free_and_retried_once_by_the_platform,
    test_first_redo_is_free_and_the_second_is_charged,
    test_switching_segment_motion_off_renders_again_without_planning,
    test_the_batch_view_carries_the_repairs_of_the_shown_plan,
    test_the_retry_failing_too_marks_the_item_failed_and_charges_nothing,
    test_user_or_configuration_stops_are_not_retried,
    test_whole_suite_templates_hide_the_segment_switches,
)
from tests.test_video_work_editing_redo_postgres import (  # noqa: F401
    postgres_url,
    video,
)
