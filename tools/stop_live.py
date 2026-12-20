"""Close existing connections to the dedicated conversation hub after switching it off."""
import argparse

from azure.core.exceptions import AzureError

from shelfscan import live


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('connection_file')
    args = parser.parse_args()
    try:
        live.disconnect_clients(live.connection_from_file(args.connection_file))
    except (AzureError, OSError, ValueError) as exc:
        parser.exit(1, f'Could not close the existing conversation connections ({type(exc).__name__}).\n')


if __name__ == '__main__':
    main()
