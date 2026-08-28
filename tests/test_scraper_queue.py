import unittest

from scraper.solarwinds_scraper import SolarWindsScraper


def make_event(index: int) -> dict:
    return {
        "time": str(index),
        "node": f"NODE-{index}",
        "message": f"Node NODE-{index} is Down",
    }


class ScraperQueueTests(unittest.TestCase):
    def test_events_over_batch_limit_are_delivered_later(self):
        scraper = SolarWindsScraper()
        events = [make_event(index) for index in range(25)]

        scraper._enqueue_new_events(events)
        first_batch = scraper._take_pending_events(20)
        second_batch = scraper._take_pending_events(20)
        scraper._enqueue_new_events(events)

        self.assertEqual(len(first_batch), 20)
        self.assertEqual(len(second_batch), 5)
        self.assertEqual(len(scraper._pending_events), 0)

    def test_poll_interval_has_safe_minimum(self):
        scraper = SolarWindsScraper()
        scraper.update_poll_interval(0)
        self.assertEqual(scraper.config["poll_interval"], 2)

    def test_start_refuses_while_old_thread_is_stopping(self):
        class AliveThread:
            @staticmethod
            def is_alive():
                return True

        scraper = SolarWindsScraper()
        scraper._thread = AliveThread()
        scraper._is_running = True
        scraper._stop_event.set()

        self.assertFalse(scraper.start())


if __name__ == "__main__":
    unittest.main()
