# Results: django suite

Measured on 2026-12-29 with `reposleuth eval --suite django --search`.

| Method | Right commit first | In the top 5 | Cost |
| --- | --- | --- | --- |
| Keyword search, no AI | 5 of 25 (20%, likely between 9% and 39%) | 13 of 25 (52%, likely between 33% and 70%) | $0 |
| Search with the failing test, no AI | 25 of 25 | - | $0 |

On average, the search needed 21 s and 19 test runs per bug.
These bugs were also used to improve the search, so expect less on other projects.
The agent itself has not been measured in this run. That needs a model, see `--model`.

| Bug | Keyword search | Search with the test | Test runs | Seconds |
| --- | --- | --- | --- | --- |
| sqlite-uri-folder | position 1 | right | 17 | 18 |
| async-view-not-awaited | position 2 | right | 17 | 18 |
| iterator-in-filter | not in the top 5 | right | 21 | 24 |
| dots-in-template-text | position 1 | right | 19 | 20 |
| bulk-create-late-parent | not in the top 5 | right | 25 | 27 |
| logout-keeps-user | position 1 | right | 21 | 24 |
| translated-route | position 4 | right | 21 | 22 |
| sqlite-not-connected | position 1 | right | 21 | 22 |
| constraint-on-column-name | not in the top 5 | right | 23 | 26 |
| urlize-host-names | position 2 | right | 17 | 17 |
| descending-index-check | position 5 | right | 19 | 20 |
| date-stays-text | not in the top 5 | right | 11 | 14 |
| json-null-not-found | not in the top 5 | right | 19 | 26 |
| prefetch-child-model | position 4 | right | 19 | 23 |
| outerref-in-aggregate-filter | not in the top 5 | right | 19 | 22 |
| slice-of-empty-union | position 1 | right | 21 | 27 |
| update-after-values | position 2 | right | 21 | 23 |
| m2m-exists-is-false | position 3 | right | 21 | 24 |
| order-by-count-name | not in the top 5 | right | 21 | 23 |
| property-clash | not in the top 5 | right | 11 | 11 |
| one-comma-too-many | not in the top 5 | right | 9 | 9 |
| filter-by-annotation | not in the top 5 | right | 21 | 22 |
| reload-crash | position 2 | right | 17 | 17 |
| doubly-nested-outerref | not in the top 5 | right | 19 | 20 |
| grouped-subquery | not in the top 5 | right | 21 | 22 |

## What was asked

- **sqlite-uri-folder**: If NAME in the SQLite settings is a URI such as 'file:subdir/test.db?mode=ro', Django creates a strange folder called 'file:subdir' on disk. It did not do that before.
- **async-view-not-awaited**: An async view with the decorator @transaction.non_atomic_requests now fails with "didn't return an HttpResponse object. It returned an unawaited coroutine instead". The same view worked in the last release.
- **iterator-in-filter**: Filtering an annotated column with __range and an iterator now fails with 'ValueError: not enough values to unpack (expected 2, got 0)'.
- **dots-in-template-text**: A template that contains the plain text 'a..b' in quotes, such as {{ 'a..b'|upper }}, now triggers a deprecation warning about double-dot lookups, although there is no lookup in it.
- **bulk-create-late-parent**: bulk_create() stops with an AssertionError if the primary key of the new objects is a relation to an object that was saved only after the new objects had been created in memory.
- **logout-keeps-user**: After 'await alogout(request)', request.user is still the user who just logged out. It should be an AnonymousUser.
- **translated-route**: URL patterns with a translated route, path(_('test/'), ...), crash as soon as a page is requested: 'TypeError: startswith first arg must be str or a tuple of str, not __proxy__'.
- **sqlite-not-connected**: Reading connection.features.max_query_params on SQLite before the first query crashes with "AttributeError: 'NoneType' object has no attribute 'getlimit'".
- **constraint-on-column-name**: Validating a model crashes with "FieldError: Cannot resolve keyword 'right_id' into field" if a CheckConstraint uses F('right_id') and the foreign key 'right' is excluded from the validation.
- **urlize-host-names**: The urlize template filter no longer turns host names with several dots, such as host.djangoproject.com, into links.
- **descending-index-check**: The system check reports "'indexes' refers to the nonexistent field '-name'" for a model with Index(fields=['-name']), although the field exists.
- **date-stays-text**: After objects.create(pk='2025-01-01') on a model whose primary key is a datetime, the attribute still holds the text '2025-01-01'. It used to hold the datetime that came back from the database.
- **json-null-not-found**: After bulk_update() with a JSONField set to None, filter(json_field__isnull=True) does not find the row. It looks as if the JSON value null is stored instead of an SQL NULL.
- **prefetch-child-model**: prefetch_related() with a Prefetch object whose queryset uses a child model crashes with 'OperationalError: no such column: prefetch_related_selfdirectedemployee.id'.
- **outerref-in-aggregate-filter**: Count('pk', filter=Q(pages=OuterRef('age'))) inside a Subquery fails with "FieldError: Cannot resolve keyword 'age' into field", although the outer model has a field called age.
- **slice-of-empty-union**: Calling union() without arguments and then taking a slice of the result crashes with "AttributeError: 'NoneType' object has no attribute 'elide_empty'".
- **update-after-values**: QuerySet.update() fails with KeyError: 'abs_id' when abs_id is an annotation that was also named in values() and the queryset filters on a related model.
- **m2m-exists-is-false**: exists() returns False on a many-to-many relation that does have related objects, and count() is wrong too. The through model of this relation points to a field that is not the primary key.
- **order-by-count-name**: values('book').annotate(Count('book')).order_by('book__count') fails with "FieldError: Unsupported lookup 'count' for AutoField or join on the field not permitted".
- **property-clash**: The system check says "The property 'filling_id' clashes with a related field accessor", although the model replaces that inherited property with a foreign key called filling.
- **one-comma-too-many**: The intcomma filter turns the text '-100.13' into '-,100.13' and '100000.13' into ',100,000.13'. There is one comma too many.
- **filter-by-annotation**: aggregate(count=Count('id', filter=Q(id=F('max_book_author')))) crashes with 'OperationalError: misuse of aggregate function MAX()' when max_book_author is an annotation that uses Max.
- **reload-crash**: With FORM_RENDERER set to TemplatesSetting, the development server crashes when a template file is changed: "AttributeError: 'TemplatesSetting' object has no attribute 'engine'".
- **doubly-nested-outerref**: A queryset with an Exists inside an Exists crashes with "AttributeError: 'OuterRef' object has no attribute 'contains_over_clause'" if the inner one has an annotation that uses OuterRef(OuterRef('based_in_eu')).
- **grouped-subquery**: A grouped queryset fails with 'OperationalError: no such column: aggregation_book.publisher_id' when it is used inside filter(pk__in=...).
