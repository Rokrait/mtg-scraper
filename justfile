set shell := ["bash", "-eu", "-o", "pipefail", "-c"]

# Thin wrappers around the Makefile targets (run from mtg-scraper/).
# A list is a wants file (`qty name` lines) or a Cardmarket links file.

default:
    @just --list

# Update prices, plan the cheapest sellers and put the list into the cart: `just add export/new2.txt`
add list *args:
    make --no-print-directory add LIST="{{list}}" ARGS="{{args}}"

# Scrape a list (a new list reads every printing; resumes an interrupted run)
scrape list *args:
    make --no-print-directory scrape LIST="{{list}}" ARGS="{{args}}"

# Update the prices of a list (re-reads data older than 1 h, cheapest printings only)
refresh list *args:
    make --no-print-directory refresh LIST="{{list}}" ARGS="{{args}}"

# Cheapest sellers for a list, priced on top of what is already in the cart
plan list *args:
    make --no-print-directory plan LIST="{{list}}" ARGS="{{args}}"

# Put the list's plan into the cart (run `just plan` first)
cart list *args:
    make --no-print-directory cart LIST="{{list}}" ARGS="{{args}}"

# Which lists are in the cart
cart-status:
    make --no-print-directory cart-status

# Empty the Cardmarket cart
empty-cart:
    make --no-print-directory empty-cart

# After buying the cart: forget its contents so the next plan starts fresh
cart-bought:
    make --no-print-directory cart-bought

# Start the scraper Chrome (own profile, port 9222) if it is not running
chrome:
    make --no-print-directory chrome

test:
    make --no-print-directory test
