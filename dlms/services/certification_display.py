"""Display preferences and read-only browsing for certifications and training."""
from decimal import Decimal
import re

from dlms.services import certification_time as duration


def count(value):
    if value == 'all':return 'all'
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError('Choose All or a positive whole number of certifications.')
    value = str(value).strip()
    if not re.fullmatch(r'[0-9]{1,64}', value) or int(value) < 1:
        raise ValueError('Choose All or a positive whole number of certifications.')
    return str(int(value))


def sort(value):
    if value not in ('earned','name','expiration'):
        raise ValueError('Choose Name, Earned date or Expiration date.')
    return value


def training_filters(params):
    """Carry only the library's display controls between requests."""
    filters = {}
    query = params.get('q', '').strip()[:200]
    year = params.get('year', '')
    order = params.get('sort', '')
    if query:
        filters['q'] = query
    if re.fullmatch(r'[0-9]{4}', year) and year != '0000':
        filters['year'] = year
    if order in ('oldest', 'title'):
        filters['sort'] = order
    return filters


def training_library(activities, *, query='', year='', order='newest'):
    """Browse saved courses by calendar date, independently of their renewal uses."""
    filters = training_filters(dict(q=query, year=year, sort=order))
    query, year, order = filters.get('q', ''), filters.get('year', ''), filters.get('sort', 'newest')
    years = {row['data']['completed'][:4] for row in activities}
    # Moving the last course out of a selected year should show zero matches, not all years.
    if year:
        years.add(year)
    years = sorted(years, reverse=True)
    needle = query.casefold()
    visible = []
    for row in activities:
        data = row['data']
        if year and data['completed'][:4] != year:
            continue
        if needle and needle not in data['name'].casefold() and needle not in data['provider'].casefold():
            continue
        visible.append(row)

    # Stable date sorting keeps same-day titles A–Z in both directions.
    visible.sort(key=lambda row: (row['data']['name'].casefold(), row['id']))
    if order != 'title':
        visible.sort(key=lambda row: row['data']['completed'], reverse=order == 'newest')

    def total(rows):
        minutes = sum((duration.minutes(row['data']) for row in rows), Decimal(0))
        return duration.label({'duration_minutes': minutes})

    return dict(training=visible, query=query, year=year, years=years, order=order,
                filtered_duration=total(visible), total_duration=total(activities),
                total_count=len(activities))
