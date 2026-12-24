@slow @requires_vlan_lab
Feature: Network delete confirmation
  Background:
    Given I am logged in as admin

  Scenario: Whole-network Delete uses the five-second confirm pattern
    When I open the network page
    And I click Delete on an extra network
    Then Delete should arm with its label unchanged and a confirmation toast should appear
    And expiry should restore Delete
