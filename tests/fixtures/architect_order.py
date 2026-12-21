"""Runtime assumption checked by the registered profile for examples/architect.json."""
import unittest


class FirstOccurrenceOrder(unittest.TestCase):
    def test_dictionary_keys_preserve_order_and_case(self):
        names = ["Łódź", "Berlin", "Łódź", "łódź"]
        self.assertEqual(list(dict.fromkeys(names)), ["Łódź", "Berlin", "łódź"])
