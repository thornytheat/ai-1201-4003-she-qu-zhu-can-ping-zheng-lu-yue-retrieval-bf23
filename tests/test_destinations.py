from dataclasses import replace

from mealrelay.domain import CounterListing, MealReferral
from mealrelay.handoff_board.destinations import choose, options_for
from mealrelay.lunch_mix.service import rank
from tests.runtime_data import CaseData


MEAL = {
    'counter': 'Larch Centre',
    'price_cents': 720,
    'subsidy_cents': 420,
    'available': 17,
    'handles': ['low-salt'],
    'channels': ['pickup', 'delivery'],
    'zone': 'east-loop',
    'ready_by_channel': {'pickup': 12100, 'delivery': 12520},
}


def referral(meta, key='meal-4', label='Rice porridge lunch box'):
    return MealReferral(CounterListing.parse({
        'id': key, 'label': label, 'group': 'canteen', 'begin': 9600, 'until': 21600,
        'updated': 9950, 'tags': ['porridge', 'low-salt'], 'meta': meta,
    }), 1.0, ('name-match',), {})


class TestDestinations(CaseData):
    def ask(self, **changes):
        return replace(self.query, voucher_details=self.query.voucher_details | changes)

    def test_same_counter_quotes_both_methods(self):
        found = options_for(referral(MEAL))
        self.assertEqual([item.method for item in found], ['pickup', 'delivery'])
        self.assertEqual((found[0].ready, found[1].ready), (12100, 12520))

    def test_method_specific_subsidy_changes_self_pay(self):
        meta = MEAL | {'subsidy_by_channel': {'pickup': 420, 'delivery': 300}}
        chosen, evidence = choose(referral(meta), self.ask())
        self.assertEqual(chosen.method, 'pickup')
        self.assertEqual(chosen.due(2), 600)
        # The same stall charges 840 for a delivered pair.
        self.assertEqual({item['method']: item['self_pay_cents'] for item in evidence['alternatives']},
                         {'pickup': 600, 'delivery': 840})

    def test_earlier_destination_wins(self):
        meta = MEAL | {'ready_by_channel': {'pickup': 12520, 'delivery': 12100}}
        chosen, _ = choose(referral(meta), self.ask())
        self.assertEqual(chosen.method, 'delivery')

    def test_equal_ready_times_prefer_the_delivery_run(self):
        meta = MEAL | {'ready_by_channel': {'pickup': 12400, 'delivery': 12400}}
        chosen, _ = choose(referral(meta), self.ask())
        self.assertEqual(chosen.method, 'delivery')

    def test_closed_proxy_permission_refuses_family_collection(self):
        meta = MEAL | {'ready_by_channel': {'pickup': 12200, 'delivery': 12520}, 'proxy_pickup': True}
        chosen, evidence = choose(referral(meta), self.ask(proxy_pickup=False))
        self.assertNotEqual(chosen.method, 'pickup')
        self.assertEqual(evidence['refusals'].get('proxy-pickup-not-permitted'), 1)

    def test_granted_proxy_permission_allows_the_earlier_collection(self):
        meta = MEAL | {'ready_by_channel': {'pickup': 12200, 'delivery': 12520}, 'proxy_pickup': True}
        chosen, _ = choose(referral(meta), self.ask(proxy_pickup=True))
        self.assertEqual(chosen.method, 'pickup')
        self.assertEqual(chosen.ready, 12200)

    def test_handoff_at_the_collection_cutoff_is_refused(self):
        meta = MEAL | {'ready_by_channel': {'pickup': 12600, 'delivery': 12520}}
        chosen, evidence = choose(referral(meta), self.ask())
        self.assertEqual(chosen.method, 'delivery')
        reasons = {item['method']: item['reason'] for item in evidence['alternatives']}
        self.assertEqual(reasons['pickup'], 'handoff-at-collection-deadline')

    def test_all_destinations_at_the_cutoff_are_refused(self):
        meta = MEAL | {'ready_by_channel': {'pickup': 12600, 'delivery': 12700}}
        chosen, evidence = choose(referral(meta), self.ask())
        self.assertIsNone(chosen)
        self.assertEqual(evidence['refusals'], {'handoff-at-collection-deadline': 2})

    def test_self_pay_over_the_face_ceiling_is_not_signed_out(self):
        # 760 for a delivered pair exceeds the printed 700 ceiling, and delivery is
        # the earlier destination, so it must be refused rather than signed out.
        meta = MEAL | {'subsidy_by_channel': {'pickup': 300, 'delivery': 340},
                       'ready_by_channel': {'pickup': 12500, 'delivery': 12100}}
        chosen, evidence = choose(referral(meta), self.ask(voucher_cap_cents=700))
        self.assertIsNone(chosen)
        self.assertEqual(evidence['refusals'], {'self-pay-exceeds-voucher-cap': 2})

    def test_ceiling_is_checked_per_option_against_its_own_subsidy(self):
        meta = MEAL | {'subsidy_by_channel': {'pickup': 420, 'delivery': 300}}
        # 600 for two picked-up portions fits the 700 ceiling; 840 for the
        # delivered pair does not, so the pickup is signed out.
        chosen, evidence = choose(referral(meta), self.ask(voucher_cap_cents=700))
        self.assertEqual(chosen.method, 'pickup')
        self.assertEqual(evidence['refusals'], {'self-pay-exceeds-voucher-cap': 1})
        capped = self.ask(voucher_cap_cents=1200)
        chosen, evidence = choose(referral(meta), capped)
        self.assertEqual(chosen.method, 'pickup')
        self.assertEqual(evidence['refusals'], {})

    def test_ranked_quote_uses_the_chosen_destination(self):
        meta = MEAL | {'subsidy_by_channel': {'pickup': 420, 'delivery': 300}}
        offer = referral(meta)
        quote = rank(self.query, (offer,), self.source, self.frame)
        assessment = quote.ranked_counters[0].handoff_basis['voucher_assessment']
        self.assertEqual(assessment['handoff_method'], 'pickup')
        self.assertEqual(assessment['customer_due_cents'], 600)
        self.assertEqual(assessment['voucher_value'], 840)


class TestIssuedInstructions(CaseData):
    def test_instruction_states_self_pay_and_method(self):
        result = self.desk.decide(self.request, self.actor)
        self.assertEqual(result['status'], self.demo['expected']['normal'])
        ticket = result['items'][0]
        self.assertIn('handoff_method', ticket)
        self.assertEqual(ticket['customer_due_cents'], ticket['gross_charge_cents'] - ticket['subsidy_cents'])
        self.assertIn('state-self-pay', result['checks'])

    def test_no_destination_means_no_instruction(self):
        bad = {
            'records': [{
                'id': 'meal-4', 'label': 'Rice porridge lunch box', 'group': 'canteen',
                'begin': 9600, 'until': 21600, 'updated': 9950, 'tags': ['porridge', 'low-salt'],
                'meta': MEAL | {'ready_by_channel': {'pickup': 12600, 'delivery': 12700}},
            }],
        }
        self.desk.publish({'expected_cursor': 1, 'effective': self.demo['clock'], 'patch': bad})
        result = self.desk.decide(self.request, self.actor)
        self.assertEqual(result['status'], 'manual-review')
        self.assertEqual(result['items'], [])
