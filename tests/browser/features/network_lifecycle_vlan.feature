@slow @requires_vlan_lab
Feature: VLAN network identity validation
  Background:
    Given I am logged in as admin

  Scenario: VLAN creation validates its permanent identity
    When I open the network page
    And I click Add network
    Given the blank network has VLAN on
    When I enter a duplicate VLAN id, an id outside 2 through 4094, or an invalid name
    Then the exact failing control should be highlighted with a specific toast
