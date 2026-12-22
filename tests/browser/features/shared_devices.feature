@smoke
Feature: Device filter behavior
  Background:
    Given I am logged in as admin

  Scenario: Seen filters keep independent dashboard and network state
    Given I have a second private network for seen filters
    When I change the seen-time filter on the dashboard
    And I open the Networks page
    Then each network seen-time filter should keep its own state
    When I set distinct seen-time filters on every network
    Then each network seen-time filter should keep its own state
    When I open the dashboard
    Then the dashboard seen-time filter should keep its own state
    When I open the Networks page
    Then each network seen-time filter should keep its own state
    And the seen filter cookies should be independent

  Scenario: Seen filter persists in ezui_dash after reload
    When I set the seen-time filter to 15 minutes on the dashboard
    And I reload the dashboard
    Then the seen-time filter should still be 15 minutes

  Scenario: Device polling preserves local interaction state
    When I change the seen-time filter on the dashboard
    And I wait for a dashboard poll cycle
    Then the seen-time filter should still match my last change

  Scenario: Dashboard device rows show live chrome
    When I view Known devices on the dashboard
    Then throughput cells should use down and up arrows when rows are present
    And unnamed devices should show gray unknown labels when present
    And smart-home devices should show a Smart home badge when present

  Scenario: Dashboard known devices sort by column controls
    When I view Known devices on the dashboard
    Then dashboard device sorting should order and toggle device, address, down, and up
    When I sort dashboard devices by address
    And I wait for a dashboard poll cycle
    Then dashboard device sorting should be preserved after the poll

  Scenario: Network seen devices sort by column controls
    When I view Devices seen on the LAN network card
    Then seen device sorting should order and toggle name, MAC, and address

  Scenario: Devices seen Add is edit-only on LAN
    When I view Devices seen on the LAN network card
    Then the green Add action should be hidden until I edit that card
    When I edit the LAN network card for device rows
    Then the green Add action should be visible on Devices seen rows

  Scenario: Seen Add creates one fixed address
    When I view Devices seen on the LAN network card
    And I edit the LAN network card for device rows
    And I add a seen device to the fixed-address list
    And I save the LAN network card
    Then that seen device should be a fixed address
