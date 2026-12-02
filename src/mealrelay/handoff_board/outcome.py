from collections import defaultdict
from dataclasses import dataclass
from ..domain import InputError, integer, number, string_set, wording
from .contracts import Instruction, identifier, integral
from .destinations import choose


@dataclass(frozen=True)
class CounterBalance:
    token: str
    servings: int
    subsidy: int
    price: int
    ready: int

    @classmethod
    def from_offer(cls, entry):
        record = entry.record
        counter = identifier(record, 'counter')
        balance = integral(record,'available',0)
        fee = integral(record,'price_cents',0)
        covered = integral(record,'subsidy_cents',0,largest=fee)
        ready = integral(record,'ready_at',0,largest=2**52)
        if not counter:
            raise InputError('counter handoff is missing')
        return cls(counter, balance, covered, fee, ready)


def issue(query, selection, frame=None):
    count = integer(query.voucher_details.get('requested', 1), 'order size', 1, 1000)
    tickets = []
    rejected = 0
    refused = {}
    for entry in selection.ranked_counters:
        destination, evidence = choose(entry, query, frame)
        if destination is None:
            rejected += 1
            for reason, tally in evidence['refusals'].items():
                refused[reason] = refused.get(reason, 0) + tally
            continue
        due = destination.due(count)
        gross = destination.price*count
        voucher_value = destination.subsidy*count
        if gross != due+voucher_value:
            raise InputError('voucher settlement must equal the meal charge')
        tickets.append({'id':entry.record.key, 'counter':destination.counter,'ready_at':destination.ready,
                        'handoff_method':destination.method,
                        'gross_charge_cents':gross,'voucher_family':query.voucher_details.get('voucher_family',''),
                        'portions_available':destination.servings, 'subsidy_cents':voucher_value,
                        'customer_due_cents':due, 'retrieval_channels':entry.counter_routes,
                        'destination_evidence':evidence})
    if not tickets:
        return Instruction.manual('send-to-meal-coordinator', failed_handoffs=rejected,
                                  refused_destinations=refused)
    return Instruction('offer-lunch-handoff', tuple(tickets), ('confirm-voucher-at-collection','state-self-pay'),
                       details={'requested_portions':count,'failed_handoffs':rejected,
                                'refused_destinations':refused})


def checks_for(instruction):
    by_counter = {}
    quickest = None
    lowest = None
    for offer in instruction.items:
        key = offer['counter']
        stock = offer['portions_available']
        by_counter[key] = max(by_counter.get(key,0),stock)
        ready = offer['ready_at']
        due = offer['customer_due_cents']
        quickest = ready if quickest is None else min(quickest,ready)
        lowest = due if lowest is None else min(lowest,due)
    return {'counter_count':len(by_counter),'portion_capacity':sum(by_counter.values()),
            'earliest_collection':quickest, 'lowest_due_cents':lowest}




def ops_check(brief, items):
    budget = brief.get('budget_cents')
    cutoff = brief.get('collect_before')
    groups = defaultdict(list)
    for ticket in items:
        due = ticket['customer_due_cents']
        station = ticket['counter']
        ready = ticket['ready_at']
        groups[station].append({'option':ticket['id'],'handoff_method':ticket.get('handoff_method',''),
                                'customer_due_cents':due,
                                'remaining_budget':budget-due if budget is not None else None,
                                'remaining_pickup_seconds':cutoff-ready if cutoff is not None else None})
    order = sorted(groups,key=lambda label:min(item['customer_due_cents'] for item in groups[label]))
    return {'settlement_options':[(key,groups[key]) for key in order],'voucher_family':brief.get('voucher_family','')}
