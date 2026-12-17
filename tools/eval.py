"""Print the review counts for the capture store's saved flowchart versions."""
import argparse

from shelfscan import compare
from shelfscan.store import open_store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--local')
    args = parser.parse_args()
    store = open_store(args.local)
    scope = compare.Scope(store)
    labels = compare.label_map(store, scope.runs)
    counts = compare.own_counts(scope)
    print('Flowchart  Agree  Disagree  Not found  Unanswered pulls/leads  Note-only')
    for key, label in labels.items():
        if key in counts:
            row = counts[key]
            print(f"{label:9} {row['agree']:6} {row['disagree']:9} {row['not_found']:10} "
                  f"{row['unanswered']:23} {row['note_only']:10}")


if __name__ == '__main__':
    main()
