@smoke
Feature: Dashboard behavior
  Background:
    Given I am logged in as admin

  Scenario: Dashboard boxes follow the product layout
    When I open the dashboard
    And I view the Networks box
    Then dashboard boxes should follow the specified order
    And dashboard network actions should be icon-only
    And boxes with settings should show Settings before Hide
    And each network summary should list Ports, Up for, IP address, IP, MAC, Rcvd, and Sent
    And network summary IPs should not include a CIDR suffix
    And dashboard network port chips should show the plug icon
    And the Networks box should not contain network edit forms

  Scenario: Dashboard layout choices persist
    When I open the dashboard
    And I hide the Overview dashboard box
    And I reload the dashboard layout
    Then the Overview box should stay hidden

  Scenario: Dashboard network shortcuts reach the matching card
    When I open the dashboard
    And I use the first network Settings shortcut
    Then I should land on the matching network card

  Scenario: System gauges use real home-admin readings
    When I open the dashboard
    And I view System status
    Then I should see CPU, Memory, Disk, and Connections gauges
    And gauge labels should match the server JSON data
    And gauge values should be non-empty readings

  Scenario: Dashboard device pin stays in place
    When I open the dashboard
    And I pin an available device on the dashboard
    Then the dashboard should stay open with the pin active
    When I unpin the pinned dashboard device
    Then the dashboard pin should be inactive

  Scenario: Pinning two dashboard devices queues both actions
    When I open the dashboard
    And I pin two available devices on the dashboard
    Then both dashboard pins should become active
    When I unpin both dashboard devices
    Then both dashboard pins should become inactive

  Scenario: Dashboard adblock switch changes UCI
    When I open the dashboard
    Then the dashboard should show an adblock switch
    When I toggle ad blocking off from the dashboard
    Then adblock UCI should be disabled
    When adblock settles off
    Then adblock controls should be ready again
    When I toggle ad blocking on from the dashboard
    Then adblock UCI should be enabled
    When adblock settles running
    Then dashboard adblock controls should be ready again
