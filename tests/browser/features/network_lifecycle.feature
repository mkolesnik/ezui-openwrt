@smoke
Feature: Add, update, and delete networks
  Background:
    Given I am logged in as admin

  Scenario: Only one blank network can be open
    When I open the network page
    And I click Add network
    Then one blank editing card should appear above the add box
    When I click Add network again
    Then I should be told to save or cancel the open network first
    And I cancel the open network draft

  Scenario: Custom networks default IPv6 off and can enable IPv6 addressing
    When I open the network page
    Then the LAN network should have no IPv6 addressing switch
    When I create a disposable IPv6 test network
    Then the custom network should have IPv6 addressing off with no active global address
    When I enable IPv6 addressing on the custom network and save
    Then the custom network should have IPv6 routing advertisement and DHCPv6 enabled
    When I disable IPv6 addressing on the custom network and save
    Then the custom network should have IPv6 addressing off with no active global address
    When I delete the disposable IPv6 test network
    Then the disposable IPv6 test network should be gone
