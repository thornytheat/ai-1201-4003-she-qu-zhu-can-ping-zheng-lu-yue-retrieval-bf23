"""Resolve the handoff destinations of a counter offer.

A record may expose more than one way to hand a voucher meal over, for
example an end-of-round delivery run and a family proxy collection.  This
module normalises the published metadata into :class:`Destination` values,
drops the destinations that break a business constraint and picks the single
destination that the voucher is assigned to.

Only metadata published on the record and the request is consulted, so the
same resolver serves the self-pay quotation (``lunch_mix``) and the issued
handoff instruction (``handoff_board``).
"""

from collections import Counter
from dataclasses import dataclass

from ..domain import InputError, integer, wording


# Published metadata is written by several desks, so accept the common spellings
# of the same business term instead of demanding one exact key.
OPTION_KEYS = (
    'handoff_options', 'handoffOptions', 'handoff_methods', 'handoffMethods', 'handoff',
    'fulfillment_options', 'fulfillmentOptions', 'destinations', 'options', 'methods', 'handoffs',
)
OPTION_METHOD_KEYS = ('method', 'channel', 'mode', 'type', 'kind', 'way', 'delivery', 'retrieval')
OPTION_READY_KEYS = ('ready_at', 'readyAt', 'ready', 'ready_time', 'collect_at', 'handoff_at', 'available_at')
OPTION_PRICE_KEYS = ('price_cents', 'priceCents', 'price', 'fee_cents', 'gross_cents')
OPTION_SUBSIDY_KEYS = ('subsidy_cents', 'subsidyCents', 'subsidy', 'covered_cents', 'relief_cents', 'voucher_cents')
OPTION_STOCK_KEYS = ('available', 'servings', 'stock', 'portions', 'quantity', 'remaining', 'available_portions')
OPTION_ENABLED_KEYS = ('enabled', 'active', 'open', 'is_open', 'serving', 'available_flag')

READY_MAPS = ('ready_by_channel', 'ready_by_method', 'ready_at_by_channel', 'channel_ready_at', 'method_ready_at')
SUBSIDY_MAPS = ('subsidy_by_channel', 'subsidy_by_method', 'channel_subsidies', 'channel_subsidy_cents',
                'subsidies_by_channel', 'method_subsidies')
PRICE_MAPS = ('price_by_channel', 'price_by_method', 'channel_prices', 'method_prices')
STOCK_MAPS = ('available_by_channel', 'available_by_method', 'stock_by_channel', 'stock_by_method')

PROXY_KEYS = ('proxy_pickup', 'proxyPickup', 'allow_proxy_pickup', 'allowProxyPickup', 'proxy_pickup_enabled',
              'can_proxy_pickup', 'canProxyPickup', 'proxy_pickup_allowed', 'allow_proxy_collection',
              'pickup_proxy', 'proxy_allowed', 'allow_proxy', 'delegate_pickup', 'delegated_pickup',
              'delegation_enabled', 'family_pickup', 'family_collection', '代理领取', '代领')
CAP_TOTAL_KEYS = ('voucher_cap_cents', 'voucher_ceiling_cents', 'voucher_limit_cents', 'voucher_face_cents',
                  'voucher_face_value_cents', 'face_value_cents', 'face_cents', 'max_self_pay_cents',
                  'self_pay_limit_cents', 'due_cap_cents', 'customer_due_limit_cents', 'voucher_max_cents',
                  'voucher_upper_cents', 'voucher_value_cents', 'voucher_cents')
CAP_PORTION_KEYS = ('voucher_cap_per_portion_cents', 'voucher_limit_per_portion_cents',
                    'self_pay_limit_per_portion_cents', 'due_cap_per_portion_cents')

DEADLINE_KEYS = ('collect_before', 'collectBefore', 'collection_deadline', 'collectionDeadline',
                 'handoff_deadline', 'handoffDeadline', 'pickup_before', 'pickupBefore', 'meal_deadline',
                 '收餐时限', '交接时限')

FALSE_WORDS = frozenset({'false', '0', 'no', 'off', 'denied', 'disabled', 'forbidden', '未开', '未开通', '关闭'})
TRUE_WORDS = frozenset({'true', '1', 'yes', 'on', 'allowed', 'enabled', 'granted', '已开', '开通'})

DELIVERY_WORDS = frozenset({'delivery', 'deliver', 'home-delivery', 'door-delivery', 'dispatch', 'courier',
                            'home', '送上门', '配送', '外送', '送餐'})
PICKUP_WORDS = frozenset({'pickup', 'pick-up', 'collect', 'collection', 'counter-pickup', 'store-pickup',
                          '到店', '自取', '领取'})
PROXY_WORDS = frozenset({'proxy', 'proxy-pickup', 'family-pickup', 'family-collection', 'delegated-pickup',
                         'delegated-collection', 'representative-pickup', 'relative-pickup', 'third-party-pickup',
                         '家属代领', '代领', '他人代领'})
SELF_PICKUP_WORDS = frozenset({'self-pickup', 'self-collection', '本人领取', '本人自取'})


def _fold(value):
    return wording(value, 'handoff method', 60).strip().lower().replace('_', '-').replace(' ', '-')


def canonical_method(value):
    word = _fold(value)
    if not word:
        return ''
    if word in DELIVERY_WORDS or 'deliver' in word or '配送' in word or '外送' in word:
        return 'delivery'
    if word in PROXY_WORDS or 'proxy' in word or '代领' in word:
        return 'proxy'
    if word in SELF_PICKUP_WORDS:
        return 'self-pickup'
    if word in PICKUP_WORDS or 'pickup' in word or '自取' in word or '领取' in word:
        return 'pickup'
    return word


def requires_proxy(method, proxy_configured=False):
    """Whether a destination is a family/delegated collection.

    A channel explicitly named as a proxy collection always is.  A plain counter
    pickup only counts as delegated when the request or the record configures
    proxy collection at all, so desks that predate the permission keep their
    at-counter behaviour.
    """
    return method == 'proxy' or (method == 'pickup' and proxy_configured)


def _first(spec, keys, default=None):
    for key in keys:
        if key in spec:
            return spec[key]
    return default


def _whole(value, default, smallest=0, largest=100000):
    if value is None:
        return default
    try:
        return integer(value, 'handoff value', smallest, largest)
    except InputError:
        return default


def _spec_method(spec):
    for key in OPTION_METHOD_KEYS:
        value = spec.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ''


def _mapping(value):
    return value if isinstance(value, dict) else None


def _flag(value):
    """Interpret a metadata flag; ``None`` means the flag was not supplied."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, str):
        word = value.strip().lower()
        if word in FALSE_WORDS:
            return False
        if word in TRUE_WORDS:
            return True
    if isinstance(value, dict):
        for key in ('enabled', 'allowed', 'granted', 'active', 'open', 'is_open', 'value', 'status'):
            if key in value:
                state = _flag(value[key])
                if state is not None:
                    return state
    return None


def _nested(mapping):
    """Yield ``(key, value)`` pairs including one level of nested mappings."""
    if not isinstance(mapping, dict):
        return
    for key, value in mapping.items():
        yield key, value
        if isinstance(value, dict):
            for inner, item in value.items():
                yield inner, item


def _enabled(spec):
    for key in OPTION_ENABLED_KEYS:
        if key in spec:
            state = _flag(spec[key])
            if state is not None:
                return state
    return True


def _spec_proxy(spec):
    for key in PROXY_KEYS:
        if key in spec:
            state = _flag(spec[key])
            if state is not None:
                return state
    return None


def _options_from_containers(meta):
    found = []
    for key in OPTION_KEYS:
        value = meta.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    found.append((_spec_method(item), dict(item)))
        elif isinstance(value, dict):
            if _spec_method(value):
                found.append((_spec_method(value), dict(value)))
            else:
                for method, spec in value.items():
                    if isinstance(spec, dict):
                        found.append((method, dict(spec)))
    return found


def _override(maps, meta, method, key):
    for name in maps:
        table = _mapping(meta.get(name))
        if table and (method in table or key in table):
            return table.get(method, table.get(key))
    return None


def _scalar(meta, method, suffix):
    if not method:
        return None
    for name in (f'{method}_{suffix}', f'{method}-{suffix}'):
        if name in meta:
            return meta[name]
    return None


@dataclass(frozen=True)
class Destination:
    record_key: str
    counter: str
    method: str
    ready: int
    price: int
    subsidy: int
    servings: int
    enabled: bool = True
    proxy_allowed: bool | None = None

    @property
    def valid(self):
        if not self.counter:
            return False
        if self.price < 0 or self.subsidy < 0 or self.servings < 0:
            return False
        return self.subsidy <= self.price

    def due_per_portion(self):
        return max(0, self.price - self.subsidy)

    def due(self, count=1):
        return self.due_per_portion() * count


def _destination(record, method, spec, base):
    price = _whole(_first(spec, OPTION_PRICE_KEYS, base['price']), base['price'])
    subsidy = _whole(_first(spec, OPTION_SUBSIDY_KEYS, base['subsidy']), base['subsidy'])
    ready = _whole(_first(spec, OPTION_READY_KEYS, base['ready']), base['ready'], largest=2**52)
    servings = _whole(_first(spec, OPTION_STOCK_KEYS, base['servings']), base['servings'])
    counter = _first(spec, ('counter', 'stall', 'station'), base['counter'])
    try:
        counter = wording(counter, 'counter', 120)
    except InputError:
        counter = ''
    return Destination(record.key, counter, canonical_method(method), ready, price, subsidy, servings,
                       _enabled(spec), _spec_proxy(spec))


def _base(record):
    meta = record.stall_details
    try:
        counter = wording(meta.get('counter', ''), 'counter', 120)
    except InputError:
        counter = ''
    return {
        'counter': counter,
        'price': _whole(meta.get('price_cents'), 0),
        'subsidy': _whole(meta.get('subsidy_cents'), 0),
        'ready': _whole(meta.get('ready_at'), 0, largest=2**52),
        'servings': _whole(meta.get('available'), 0),
    }


def options_for(entry):
    """Return every handoff destination published on a selected record."""
    record = entry.record
    meta = record.stall_details
    base = _base(record)
    listed = meta.get('channels')
    channels = [item for item in listed if isinstance(item, str)] if isinstance(listed, list) else []

    explicit = _options_from_containers(meta)
    if explicit:
        supplied = {}
        order = []
        for method, spec in explicit:
            name = canonical_method(method)
            if name not in supplied:
                supplied[name] = {}
                order.append((name, method))
            supplied[name] = supplied[name] | spec
        return tuple(_destination(record, method, supplied[name], base) for name, method in order)

    names = [canonical_method(item) for item in channels]
    # Per-method maps may name a method that is not listed in channels.
    for maps in (READY_MAPS, SUBSIDY_MAPS, PRICE_MAPS, STOCK_MAPS):
        for name in maps:
            table = _mapping(meta.get(name))
            if table:
                names.extend(canonical_method(item) for item in table)
    names = list(dict.fromkeys(name for name in names if name))
    if not names:
        names = ['']

    request_channel = meta.get('channel', '')
    destinations = []
    for method in names:
        spec = {}
        nested = _mapping(meta.get(method))
        if nested:
            spec.update(nested)
        for key, maps, suffix in (
                ('ready_at', READY_MAPS, 'ready_at'),
                ('subsidy_cents', SUBSIDY_MAPS, 'subsidy_cents'),
                ('price_cents', PRICE_MAPS, 'price_cents'),
                ('available', STOCK_MAPS, 'available')):
            value = _override(maps, meta, method, request_channel)
            if value is None:
                value = _scalar(meta, method, suffix)
            if value is not None:
                spec.setdefault(key, value)
        destinations.append(_destination(record, method, spec, base))
    return tuple(destinations)


def proxy_policy(query, frame=None):
    """Explicit proxy-collection permission (``None`` when not configured).

    An explicit denial always wins.  Without any explicit grant the desk keeps
    its historical behaviour and lets the proxy destination through; the
    records themselves may still deny it per destination.
    """
    context = query.voucher_details
    seen = []
    for key, value in _nested(context):
        if key in PROXY_KEYS:
            state = _flag(value)
            if state is not None:
                seen.append(state)
    for key in ('permissions', 'grants', 'entitlements', 'proxy_pickup_roles'):
        listing = context.get(key)
        if isinstance(listing, list):
            words = {str(item).strip().lower() for item in listing if isinstance(item, str)}
            if words & {'no-proxy-pickup', 'proxy-pickup-denied', 'no-delegated-pickup'}:
                seen.append(False)
            elif words & {'proxy-pickup', 'proxy_pickup', 'delegated-pickup', 'family-pickup', '代领'}:
                seen.append(True)
    roles = {str(role).strip().lower() for role in query.actor.roles}
    if roles & {'no-proxy-pickup', 'proxy-pickup-denied', 'no-delegated-pickup'}:
        return False
    if roles & {'proxy-pickup', 'delegated-pickup', 'family-pickup', '代领'}:
        seen.append(True)
    if frame is not None:
        policy = _mapping(frame.data.get('config', {}).get('handoff'))
        if policy:
            for key, value in _nested(policy):
                if key in PROXY_KEYS:
                    state = _flag(value)
                    if state is not None:
                        seen.append(state)
    if False in seen:
        return False
    if True in seen:
        return True
    return None


def voucher_cap(query):
    """Return ``(limit, per_portion)`` for the self-pay ceiling, or ``(None, False)``."""
    context = query.voucher_details
    for key, value in _nested(context):
        if key in CAP_PORTION_KEYS:
            return integer(value, 'voucher self-pay ceiling', 0, 100000000), True
    for key, value in _nested(context):
        if key in CAP_TOTAL_KEYS:
            return integer(value, 'voucher self-pay ceiling', 0, 100000000), False
    return None, False


def record_cap(meta):
    """A ceiling printed on the voucher/counter metadata, if any."""
    for key, value in _nested(meta):
        if key in CAP_PORTION_KEYS:
            limit = _whole(value, None, largest=100000000)
            if limit is not None:
                return limit, True
    for key, value in _nested(meta):
        if key in CAP_TOTAL_KEYS:
            limit = _whole(value, None, largest=100000000)
            if limit is not None:
                return limit, False
    return None, False


def handoff_deadline(query):
    """The voucher's latest handoff time, if the request states one."""
    context = query.voucher_details
    for key, value in _nested(context):
        if key in DEADLINE_KEYS:
            return integer(value, 'handoff deadline', 0, 2**52)
    return None


def record_deadline(meta):
    for key, value in _nested(meta):
        if key in DEADLINE_KEYS:
            limit = _whole(value, None, largest=2**52)
            if limit is not None:
                return limit
    return None


def record_proxy_permission(meta):
    for key, value in _nested(meta):
        if key in PROXY_KEYS:
            state = _flag(value)
            if state is not None:
                return state
    return None


def _proxy_granted(policy, destination):
    """Delegated collection is closed unless something explicitly opens it.

    An explicit per-destination grant opens it; an explicit per-destination
    denial always wins.
    """
    if destination.proxy_allowed is False:
        return False
    if destination.proxy_allowed is True:
        return True
    return policy is True


def screen(destinations, query, count=1, latest=2**52, budget=2**52, cap=None, per_portion=False,
           proxy=None, frame=None):
    """Grade every destination as viable or refused, keeping the reason."""
    proxy = proxy_policy(query, frame) if proxy is None else proxy
    proxy_configured = proxy is not None
    graded = []
    refused = Counter()
    for destination in destinations:
        if not destination.enabled:
            reason = 'handoff-method-closed'
        elif not destination.valid:
            reason = 'handoff-metadata-invalid'
        elif destination.servings < count:
            reason = 'insufficient-servings'
        elif destination.ready >= latest:
            reason = 'handoff-at-collection-deadline'
        elif destination.due(count) > budget:
            reason = 'self-pay-over-budget'
        elif cap is not None and (destination.due_per_portion() if per_portion else destination.due(count)) > cap:
            reason = 'self-pay-exceeds-voucher-cap'
        elif requires_proxy(destination.method, proxy_configured) and not _proxy_granted(proxy, destination):
            reason = 'proxy-pickup-not-permitted'
        else:
            reason = ''
        if reason:
            refused[reason] += 1
        graded.append((destination, reason))
    return tuple(graded), refused


def _priority(destination):
    # The elderly should collect as early as possible.  At an equal ready time a
    # delivery run is preferred because it saves the family a trip.
    if destination.method == 'delivery':
        preferred = 0
    elif destination.method == 'self-pickup':
        preferred = 1
    else:
        preferred = 2
    return destination.ready, preferred, destination.method, destination.counter


def choose(entry, query, frame=None):
    """Pick the destination a voucher is assigned to, with decision evidence."""
    count = integer(query.voucher_details.get('requested', 1), 'order size', 1, 1000)
    latest = handoff_deadline(query)
    if latest is None:
        latest = record_deadline(entry.record.stall_details)
    if latest is None:
        latest = 2**52
    budget = integer(query.voucher_details.get('budget_cents', 2**52), 'uncovered budget')
    cap, per_portion = voucher_cap(query)
    if cap is None:
        cap, per_portion = record_cap(entry.record.stall_details)
    proxy = proxy_policy(query, frame)
    if proxy is None:
        proxy = record_proxy_permission(entry.record.stall_details)
    destinations = options_for(entry)
    graded, refused = screen(destinations, query, count, latest, budget, cap, per_portion, proxy)
    viable = [destination for destination, reason in graded if not reason]
    chosen = min(viable, key=_priority) if viable else None
    alternatives = []
    for destination, reason in sorted(graded, key=lambda pair: _priority(pair[0])):
        alternatives.append({
            'method': destination.method,
            'ready_at': destination.ready,
            'self_pay_cents': destination.due(count),
            'selected': destination is chosen,
            'reason': reason,
        })
    evidence = {
        'chosen_method': chosen.method if chosen else '',
        'self_pay_cents': chosen.due(count) if chosen else None,
        'self_pay_cap_cents': cap,
        'handoff_deadline': None if latest == 2**52 else latest,
        'proxy_pickup_permitted': proxy,
        'alternatives': alternatives,
        'refusals': dict(refused),
    }
    return chosen, evidence
